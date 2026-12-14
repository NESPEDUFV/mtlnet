# Third-party code

The code in this branch is released under the MIT License (see `LICENSE`), except where noted below.
Parts of it derive from other projects, whose notices and licences apply to those parts.

| Path | Origin | Licence of the origin |
|---|---|---|
| `code/research/embeddings/hgi/` | based on the implementation of HGI by Weiming Huang, Daokun Zhang, and Gengchen Mai, <https://github.com/RightBank/HGI> | MIT |
| `code/research/embeddings/hgi/model/SetTransformer.py` | modified from <https://github.com/juho-lee/set_transformer> | MIT |
| `code/src/losses/pcgrad/` | modification of <https://github.com/WeiChengTseng/Pytorch-PCGrad> (Wei-Cheng Tseng, 2020) | BSD-3-Clause |
| `code/src/losses/cagrad/` | follows <https://github.com/Cranial-XIX/CAGrad> | MIT |
| `code/src/losses/` (weighting methods) | follow the interfaces of LibMTL, <https://github.com/median-research-group/LibMTL> | MIT |
| `code/research/embeddings/siren/model/spherical_harmonics_ylm.py` | analytic spherical harmonics of the `locationencoder` library (Russwurm et al., ICLR 2024), <https://github.com/MarcCoru/locationencoder> | see the header of the file; this file is **not** covered by the MIT License of this branch |
