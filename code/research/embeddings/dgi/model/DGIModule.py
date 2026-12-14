import torch
import torch.nn as nn
import torch.nn.functional as F
from torch_geometric.nn import GATConv
from torch_geometric.nn.inits import reset


class POIEncoder(nn.Module):
    """POI GCN encoder - Modelo base permanece igual"""
    def __init__(self, in_channels, hidden_channels):
        super(POIEncoder, self).__init__()
        self.conv = GATConv(in_channels, hidden_channels, heads=1, bias=True)  
        self.norm = nn.LayerNorm(hidden_channels * 1)  

    def forward(self, x, edge_index):
        """
        Executa a convolução GAT e normaliza a saída
        Removemos edge_weight pois DGI não usa pesos explícitos de arestas.
        """

        x = self.conv(x, edge_index)

        x = self.norm(x)
        return x


class Readout(nn.Module):
    """Função de leitura global (Readout)"""
    def forward(self, x):
        readout_result = torch.sigmoid(torch.mean(x, dim=0))
        return readout_result


class Discriminator(nn.Module):
    """Discriminador para aprendizado contrastivo"""
    def __init__(self, hidden_dim):
        super(Discriminator, self).__init__()
        self.linear = nn.Linear(hidden_dim * 1, 1)  # O GAT usa 4 cabeças, então o embedding é 4x hidden_dim

    def forward(self, summary, x):

        summary = summary.expand_as(x)
        score = self.linear(summary * x) 

        return score

class DGIModule(nn.Module):
    """Deep Graph Infomax (DGI) - Modelo final"""
    # How the negative sample is made (opt-in, JISA 2026-11-28; the default is the historical build):
    #   'embeddings' (default): a row permutation of the encoder's OUTPUT, x[perm]. Positives and negatives are then
    #       the same multiset of discriminator scores, so the loss cannot go below 2 ln 2 and the encoder learns little.
    #   'features': the DGI paper's corruption (Velickovic et al., 2019): shuffle the rows of the node FEATURES, keep the
    #       adjacency, and run the SAME encoder on them: x_corrupted = poi_encoder(data.x[perm], edge_index).
    # The permutation is drawn at the same point in both modes, so the default mode's RNG stream is unchanged.
    CORRUPTIONS = ("embeddings", "features")

    def __init__(self, hidden_channels, in_channels=7, corruption="embeddings"):
        super(DGIModule, self).__init__()
        if corruption not in self.CORRUPTIONS:
            raise ValueError(f"corruption must be one of {self.CORRUPTIONS}, got {corruption!r}")
        self.hidden_channels = hidden_channels
        self.corruption = corruption
        
        # in_channels: 7 = the category one-hot width of the default features; the opt-in
        # covisit mode feeds `dim` columns (research/embeddings/dgi/feature_modes.py).
        self.poi_encoder = POIEncoder(in_channels, hidden_channels)

        self.readout = Readout()

        self.discriminator = Discriminator(hidden_channels)

        self.reset_parameters()

    def reset_parameters(self):

        reset(self.poi_encoder)
        nn.init.xavier_uniform_(self.discriminator.linear.weight)  # Xavier ajuda a evitar explosão de gradientes

    def forward(self, data):
        """Gera embeddings para o grafo"""

        x = self.poi_encoder(data.x, data.edge_index)  # Passa os nós pelo encoder
        summary = self.readout(x)  # Obtém a representação global do grafo

        permuted_idx = torch.randperm(x.size(0))  # Gera um índice aleatório para embaralhar
        if self.corruption == "features":
            # DGI paper: corrupted graph = shuffled node features, same edges, same encoder
            x_corrupted = self.poi_encoder(data.x[permuted_idx], data.edge_index)
        else:
            x_corrupted = x[permuted_idx]  # Embeddings corrompidos (historical default)

        pos_score = self.discriminator(summary, x)  # Score para embeddings reai
        neg_score = self.discriminator(summary, x_corrupted)  # Score para embeddings corrompidos

        return pos_score, neg_score

    def loss(self, pos_score, neg_score):
        """
        Função de perda baseada em Binary Cross Entropy (BCE)
        """
        pos_loss = F.binary_cross_entropy_with_logits(pos_score, torch.ones_like(pos_score))  # BCE para positivos
        neg_loss = F.binary_cross_entropy_with_logits(neg_score, torch.zeros_like(neg_score))  # BCE para negativos

        return pos_loss + neg_loss  # Soma das perdas

    def __repr__(self):
        return f'{self.__class__.__name__}({self.hidden_channels})'
