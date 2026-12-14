"""POI-level encoder for HGI using Graph Convolutional Networks."""

import torch
import torch.nn as nn
from torch_geometric.nn import GCNConv


class POIEncoder(nn.Module):
    """
    POI-level encoder using Graph Convolutional Network.

    This encoder processes POI features and spatial graph structure to create
    POI-level representations.
    """

    def __init__(self, in_channels, hidden_channels):
        """
        Initialize POI encoder.

        Args:
            in_channels: Input feature dimension
            hidden_channels: Hidden dimension
        """
        super(POIEncoder, self).__init__()
        self.in_channels = in_channels
        self.hidden_channels = hidden_channels

        # Graph convolutional layer
        self.conv = GCNConv(in_channels, hidden_channels, cached=True, bias=True)

        # PReLU activation (channelwise — matches canonical RightBank/HGI)
        self.prelu = nn.PReLU(hidden_channels)

    def forward(self, x, edge_index, edge_weight):
        """
        Forward pass through POI encoder.

        Args:
            x: Node features [num_nodes, in_channels]
            edge_index: Graph connectivity [2, num_edges]
            edge_weight: Edge weights [num_edges]

        Returns:
            POI embeddings [num_nodes, hidden_channels]
        """
        # Apply graph convolution
        x = self.conv(x, edge_index, edge_weight)

        # Apply PReLU activation
        x = self.prelu(x)

        return x

    def __repr__(self):
        return (f'{self.__class__.__name__}('
                f'in={self.in_channels}, '
                f'hidden={self.hidden_channels})')


class SplitPOIEncoder(nn.Module):
    """Opt-in POI encoder for ``feature_split`` (JISA HGI-ctx ``split_recon1``; default HGI never builds it).

    Only the ``propagate`` columns travel along the POI graph; every column of the node's OWN row enters
    through an unpropagated linear skip::

        h_i = PReLU( [GCN(x[:, propagate])]_i + x_i V )  =  PReLU( W' [ (Â x_prop)_i ‖ x_i ] + b )

    i.e. the GCN-propagated block concatenated with the node's own row, then one linear map + PReLU, so
    the embedding stays ``hidden_channels`` wide for the region readout. A ``skip`` column of a neighbour
    j therefore never reaches node i (no message carries it): with fold-aware context tables this removes
    the 2-hop own-label echo (j's context share contains i's label). The node's own propagate columns
    enter both through the GCN self-loop and the skip (untied self weight), exactly as the exploratory
    ``split_recon1`` encoder (scripts/jisa/explore/hgi_prep/hgi_prep_probe.py ``Encoder``) that was measured.
    """

    def __init__(self, in_channels, hidden_channels, propagate_idx):
        super().__init__()
        prop = torch.as_tensor(list(propagate_idx), dtype=torch.long)
        if prop.numel() == 0 or prop.unique().numel() != prop.numel():
            raise ValueError("SplitPOIEncoder: propagate_idx must be a non-empty list of distinct columns")
        if int(prop.min()) < 0 or int(prop.max()) >= in_channels:
            raise ValueError(f"SplitPOIEncoder: propagate_idx out of range for {in_channels} channels")
        self.in_channels = in_channels
        self.hidden_channels = hidden_channels
        self.register_buffer("propagate_idx", prop, persistent=False)
        self.conv = GCNConv(prop.numel(), hidden_channels, cached=True, bias=True)
        self.skip = nn.Linear(in_channels, hidden_channels, bias=False)
        self.prelu = nn.PReLU(hidden_channels)

    def forward(self, x, edge_index, edge_weight):
        z = self.conv(x.index_select(1, self.propagate_idx), edge_index, edge_weight) + self.skip(x)
        return self.prelu(z)

    def __repr__(self):
        return (f'{self.__class__.__name__}(in={self.in_channels}, '
                f'propagate={self.propagate_idx.numel()}, hidden={self.hidden_channels})')
