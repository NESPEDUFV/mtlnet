"""
SIREN(SH) location encoder — the spatial encoder of the CoUrb 2026 paper (ST-MTLNet).

Source of record: the notebook
``temp/tarik-new/SIREN_Nova_Implementacao.ipynb``. The notebook does not define the
network itself: cells 4-6 clone https://github.com/MarcCoru/locationencoder and
``from locationencoder import LocationEncoder``; cell 18 builds

    hparams = dict(legendre_polys=10, dim_hidden=64, num_layers=2,
                   optimizer=dict(lr=1e-3, wd=0.0), num_classes=64)
    model = LocationEncoder("sphericalharmonics", "siren", hparams)

so the network is ``SirenNet(SphericalHarmonics(lon, lat))`` from that library
(Russwurm, Klemmer, Rolf, Zbinden, Tuia — "Geographic Location Encoding with
Spherical Harmonics and Sinusoidal Representation Networks", ICLR 2024).

PORTED from the local copy ``temp/tarik-new/locationencoder-main/`` — only what the
notebook's path executes:

* ``Sine``, ``Siren``, ``SirenNet``  <- ``locationencoder/nn/siren.py``
  (sha256 a10d293c...). The ``mods`` (latent modulation) argument of
  ``SirenNet.forward`` is dropped together with ``Modulator``/``SirenWrapper`` and the
  ``einops`` dependency: ``LocationEncoder.forward`` never passes ``mods``, and with
  ``mods=None`` upstream's ``cast_tuple``/``exists(mod)`` branch is a no-op.
* ``SphericalHarmonics`` (analytic path only) <- ``locationencoder/pe/spherical_harmonics.py``
  (sha256 9827e9ab...). ``get_positional_encoding`` in ``locationencoder.py`` sets
  ``harmonics_calculation="analytic"`` when the key is absent (it is absent in cell 18).
* ``SirenLocationEncoder`` <- ``LocationEncoder`` in ``locationencoder/locationencoder.py``
  (sha256 6e158fed...), minus the PyTorch-Lightning shell (training/validation/test
  steps, ``loss_fn``, ``save_hyperparameters``, ``configure_optimizers``) that the
  notebook never calls: it trains with its own ``run_epoch`` and its own
  ``torch.optim.Adam``. Submodule names ``positional_encoder`` / ``neural_network``
  are kept, so ``state_dict`` keys are identical to the library's ``LocationEncoder``.

``contrastive_bce`` is verbatim from notebook cell 18.

Constants and where they come from (all upstream defaults unless noted):

* ``legendre_polys=10``  -> 10*10 = 100 SH features   (notebook cell 18; ``L*M`` in
  ``SphericalHarmonics.__init__``)
* ``dim_hidden=64``, ``num_layers=2``, ``dim_out=64`` (notebook cell 18: ``num_classes=64``)
* ``w0=1.``, ``w0_initial=30.``, ``c=6.``, ``use_bias=True``, ``final_activation=None``
  (-> Identity), ``degreeinput=False``  (``SirenNet``/``Siren`` signature defaults)
* ``dropout=False`` — ``get_neural_network`` passes ``hparams['dropout']`` only if the key
  exists; cell 18 has no such key. The network therefore has NO stochastic layer, so
  train/eval mode does not change its output.
* Input: ``(lon, lat)`` in DEGREES, longitude first (notebook cell 9:
  ``np.stack([longitude, latitude], axis=1)``). ``SphericalHarmonics.forward`` maps
  ``phi = deg2rad(lon + 180)``, ``theta = deg2rad(lat + 90)``. No other normalization.
* Output: raw 64-d ``SirenNet`` output, NOT L2-normalized (notebook cell 19 stores
  ``model(coords)`` directly; normalization only happens inside the loss and in the
  Recall@20 diagnostic).
"""

import math

import torch
import torch.nn.functional as F
from torch import nn

from embeddings.siren.model.spherical_harmonics_ylm import SH as SH_analytic


# ---------------------------------------------------------------------------
# locationencoder/nn/siren.py (helpers + sine activation + siren layer + net)
# ---------------------------------------------------------------------------

def exists(val):
    return val is not None


class Sine(nn.Module):
    def __init__(self, w0=1.):
        super().__init__()
        self.w0 = w0

    def forward(self, x):
        return torch.sin(self.w0 * x)


class Siren(nn.Module):
    def __init__(self, dim_in, dim_out, w0=1., c=6., is_first=False, use_bias=True,
                 activation=None, dropout=False):
        super().__init__()
        self.dim_in = dim_in
        self.is_first = is_first
        self.dim_out = dim_out
        self.dropout = dropout

        weight = torch.zeros(dim_out, dim_in)
        bias = torch.zeros(dim_out) if use_bias else None
        self.init_(weight, bias, c=c, w0=w0)

        self.weight = nn.Parameter(weight)
        self.bias = nn.Parameter(bias) if use_bias else None
        self.activation = Sine(w0) if activation is None else activation

    def init_(self, weight, bias, c, w0):
        dim = self.dim_in

        w_std = (1 / dim) if self.is_first else (math.sqrt(c / dim) / w0)
        weight.uniform_(-w_std, w_std)

        if exists(bias):
            bias.uniform_(-w_std, w_std)

    def forward(self, x):
        out = F.linear(x, self.weight, self.bias)
        if self.dropout:
            out = F.dropout(out, training=self.training)
        out = self.activation(out)
        return out


class SirenNet(nn.Module):
    def __init__(self, dim_in, dim_hidden, dim_out, num_layers, w0=1., w0_initial=30.,
                 use_bias=True, final_activation=None, degreeinput=False, dropout=False):
        super().__init__()
        self.num_layers = num_layers
        self.dim_hidden = dim_hidden
        self.degreeinput = degreeinput

        self.layers = nn.ModuleList([])
        for ind in range(num_layers):
            is_first = ind == 0
            layer_w0 = w0_initial if is_first else w0
            layer_dim_in = dim_in if is_first else dim_hidden

            self.layers.append(Siren(
                dim_in=layer_dim_in,
                dim_out=dim_hidden,
                w0=layer_w0,
                use_bias=use_bias,
                is_first=is_first,
                dropout=dropout
            ))

        final_activation = nn.Identity() if not exists(final_activation) else final_activation
        self.last_layer = Siren(dim_in=dim_hidden, dim_out=dim_out, w0=w0, use_bias=use_bias,
                                activation=final_activation, dropout=False)

    def forward(self, x):
        # do some normalization to bring degrees in a -pi to pi range
        if self.degreeinput:
            x = torch.deg2rad(x) - torch.pi

        for layer in self.layers:
            x = layer(x)

        return self.last_layer(x)


# ---------------------------------------------------------------------------
# locationencoder/pe/spherical_harmonics.py (analytic path)
# ---------------------------------------------------------------------------

class SphericalHarmonics(nn.Module):
    def __init__(self, legendre_polys: int = 10):
        """
        legendre_polys: determines the number of legendre polynomials.
                        more polynomials lead more fine-grained resolutions
        Only the upstream "analytic" calculation is ported (the notebook path).
        The ported analytic table covers l < 10, i.e. legendre_polys <= 10.
        """
        super(SphericalHarmonics, self).__init__()
        if int(legendre_polys) > 10:
            raise ValueError(
                "Only l < 10 analytic harmonics are ported (notebook uses "
                f"legendre_polys=10); got legendre_polys={legendre_polys}."
            )
        self.L, self.M = int(legendre_polys), int(legendre_polys)
        self.embedding_dim = self.L * self.M
        self.SH = SH_analytic

    def forward(self, lonlat):
        lon, lat = lonlat[:, 0], lonlat[:, 1]

        # convert degree to rad
        phi = torch.deg2rad(lon + 180)
        theta = torch.deg2rad(lat + 90)

        Y = []
        for l in range(self.L):
            for m in range(-l, l + 1):
                y = self.SH(m, l, phi, theta)
                if isinstance(y, float):
                    y = y * torch.ones_like(phi)
                Y.append(y)

        return torch.stack(Y, dim=-1)


# ---------------------------------------------------------------------------
# locationencoder/locationencoder.py :: LocationEncoder (forward path only)
# ---------------------------------------------------------------------------

class SirenLocationEncoder(nn.Module):
    """``LocationEncoder("sphericalharmonics", "siren", hparams)`` without Lightning.

    Args mirror the notebook's ``hparams`` keys (cell 18):
        legendre_polys=10, dim_hidden=64, num_layers=2, num_classes=64.
    ``num_classes`` is the output (embedding) dimension.
    """

    def __init__(self, legendre_polys: int = 10, dim_hidden: int = 64,
                 num_layers: int = 2, num_classes: int = 64, dropout: bool = False):
        super().__init__()
        self.positional_encoder = SphericalHarmonics(legendre_polys=legendre_polys)
        self.neural_network = SirenNet(
            dim_in=self.positional_encoder.embedding_dim,
            dim_hidden=dim_hidden,
            num_layers=num_layers,
            dim_out=num_classes,
            dropout=dropout,
        )

    def forward(self, lonlats):
        embedding = self.positional_encoder(lonlats)
        return self.neural_network(embedding)


# ---------------------------------------------------------------------------
# Notebook cell 18 — loss
# ---------------------------------------------------------------------------

def contrastive_bce(z_i, z_j, label, tau=0.15):
    z_i = F.normalize(z_i, dim=1)
    z_j = F.normalize(z_j, dim=1)
    sim = F.cosine_similarity(z_i, z_j, dim=1)
    logits = sim / tau
    targets = label.float().to(z_i.device)
    return F.binary_cross_entropy_with_logits(logits, targets)
