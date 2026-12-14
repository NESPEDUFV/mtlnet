import argparse
import contextlib
from torch.optim.lr_scheduler import StepLR
from torch.nn.utils import clip_grad_norm_
from torch_geometric.data import Data
from tqdm import tqdm
import os
import torch
import pickle as pkl
import pandas as pd

from configs.model import InputsConfig
from configs.paths import IoPaths, EmbeddingEngine
from embeddings.dgi.model.DGIModule import DGIModule


def train(data, model, optimizer, scheduler, args):
    model.train()

    optimizer.zero_grad()

    # Forward pass
    pos_score, neg_score = model(data)
    # Cálculo da perda
    loss = model.loss(pos_score, neg_score)

    # Backpropagation
    loss.backward()

    # Clip de gradientes
    clip_grad_norm_(model.parameters(), max_norm=args.max_norm)

    # Atualização dos pesos
    optimizer.step()
    scheduler.step()

    return loss.item()


@contextlib.contextmanager
def _seeded_threads(seed):
    """A seeded build trains on ONE CPU thread (override: DGI_NUM_THREADS=N, 0 = leave as is).

    Unseeded builds (the default) never enter this path. See ``create_embedding`` for the
    measurement behind the 1-thread default.
    """
    if seed is None:
        yield
        return
    target = int(os.environ.get("DGI_NUM_THREADS", "1"))
    previous = torch.get_num_threads()
    if target <= 0 or target == previous:
        yield
        return
    try:
        torch.set_num_threads(target)
        yield
    finally:
        torch.set_num_threads(previous)


def create_embedding(city, args):
    # Opt-in seed (args.seed, default None = unseeded, the historical behaviour): seeds python,
    # numpy, torch (+CUDA) and libc rand (embeddings.hgi.utils.seed_all) before the model init, so
    # the init and the per-epoch corruption permutation are fixed. Exact reproducibility holds on
    # CPU (device='cpu'); CUDA/MPS scatter reductions are not bit-reproducible.
    seed = getattr(args, "seed", None)
    with _seeded_threads(seed):
        _create_embedding(city, args, seed)


def _create_embedding(city, args, seed):
    output_folder = IoPaths.DGI.get_state_dir(city)
    output_folder.mkdir(parents=True, exist_ok=True)

    # Carregando os dados (read before the model so its input width follows the node features;
    # unpickling consumes no RNG, so the default build draws exactly as before)
    with open(IoPaths.DGI.get_inter_file(city), 'rb') as handle:
        city_dict = pkl.load(handle)

    if seed is not None:
        from embeddings.hgi.utils import seed_all
        seed_all(seed)

    # Instanciando o modelo
    in_channels = int(city_dict['embedding_array_test'].shape[1])
    # corruption: opt-in (JISA 2026-11-28); absent / 'embeddings' = the historical build, byte for byte
    model = DGIModule(hidden_channels=args.dim, in_channels=in_channels,
                      corruption=getattr(args, 'corruption', 'embeddings')).to(args.device)
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr)
    scheduler = StepLR(optimizer, step_size=20, gamma=args.gamma)
    # scheduler = OneCycleLR(optimizer, max_lr=args.lr * 100,
    #                         steps_per_epoch=args.epoch, epochs=args.epoch)

    data = Data(
        embedding_array=torch.tensor(city_dict['embedding_array'], dtype=torch.float32),
        x=torch.tensor(city_dict['embedding_array_test'], dtype=torch.float32),
        edge_index=torch.tensor(city_dict['edge_index'], dtype=torch.int64),
        edge_weight=torch.tensor(city_dict['edge_weight'], dtype=torch.float32),
        number_pois=city_dict['number_pois']
    )

    # Removendo a variável de rótulos y se necessário
    # data.y = None  # Não precisamos de rótulos para o aprendizado não supervisionado

    # Mover dados para o dispositivo correto
    place_ids = city_dict.get('place_id', [])
    category2 = city_dict.get('l_category', [])
    data = data.to(args.device)

    bar = tqdm(range(args.epoch), desc="Epochs de Treinamento")

    for epoch in bar:
        loss_train = train(data, model, optimizer, scheduler, args)
        bar.set_postfix(loss=loss_train, lr=optimizer.param_groups[0]['lr'])

    # Obter embeddings reais do encoder
    with torch.no_grad():
        model.eval()
        embeddings = model.poi_encoder(data.x, data.edge_index)

    # Salvando os embeddings
    output_path = IoPaths.get_embedd(city, EmbeddingEngine.DGI)
    embeddings_np = embeddings.cpu().numpy()

    df = pd.DataFrame(embeddings_np, columns=[f'{i}' for i in range(embeddings_np.shape[1])])
    df.insert(0, 'placeid', place_ids)
    df.insert(1, 'category', category2)
    df.to_parquet(output_path, index=False)
    print(f"Embeddings salvos em: {output_path}")
    print(f"Dimensões finais: {embeddings.shape} (deveria ser [num_pois, {args.dim * 4}])")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Create embeddings for POI data')
    parser.add_argument('--city', type=str,
                        default='Florida',
                        help='City name for processing POI data')
    parser.add_argument('--dim', type=int, default=InputsConfig.EMBEDDING_DIM,
                        help='Dimension of output representation')
    parser.add_argument('--lr', type=float, default=0.01)
    parser.add_argument('--gamma', type=float, default=1)
    parser.add_argument('--epoch', type=int, default=70)
    parser.add_argument('--device', type=str,
                        default='mps' if torch.backends.mps.is_available() else 'gpu' if torch.cuda.is_available() else 'cpu')
    parser.add_argument('--max_norm', type=float, default=0.9)
    parser.add_argument('--corruption', choices=DGIModule.CORRUPTIONS, default='embeddings')

    args = parser.parse_args()

    create_embedding(city=args.city, args=args)
