# Sentinel-2 L2A observation cadence over test AOIs

Source: https://earth-search.aws.element84.com/v1 collection `sentinel-2-c1-l2a`. AOIs ~3x3 km: `urban_durgam_cheruvu` (78.375, 17.415, 78.405, 17.445); `periurban_ameenpur` (78.3, 17.505, 78.33, 17.535); `rural_mahabubnagar` (77.96, 16.73, 77.99, 16.76)

## 1. Catalogue: distinct acquisition dates per year (and scene cloud < 20 %)

|   year |   periurban_ameenpur |   rural_mahabubnagar |   urban_durgam_cheruvu |
|-------:|---------------------:|---------------------:|-----------------------:|
|   2017 |                    1 |                    1 |                      1 |
|   2018 |                   29 |                   26 |                     28 |
|   2019 |                   56 |                   56 |                     56 |
|   2020 |                   73 |                   73 |                     73 |
|   2021 |                   71 |                   71 |                     71 |
|   2022 |                    6 |                    6 |                      6 |
|   2023 |                   72 |                   72 |                     72 |
|   2024 |                   72 |                   72 |                     72 |
|   2025 |                   87 |                   87 |                     87 |
|   2026 |                   74 |                   74 |                     74 |

|   year |   periurban_ameenpur |   rural_mahabubnagar |   urban_durgam_cheruvu |
|-------:|---------------------:|---------------------:|-----------------------:|
|   2017 |                    1 |                    1 |                      1 |
|   2018 |                   12 |                    7 |                     11 |
|   2019 |                   22 |                   18 |                     22 |
|   2020 |                   31 |                   32 |                     31 |
|   2021 |                   30 |                   26 |                     30 |
|   2022 |                    3 |                    3 |                      3 |
|   2023 |                   36 |                   33 |                     36 |
|   2024 |                   34 |                   30 |                     34 |
|   2025 |                   37 |                   35 |                     37 |
|   2026 |                   37 |                   36 |                     37 |

## 2. Pixel level (SCL inside AOI, >= 90 % clear), mean per calendar month, 2023-2025

Acquisitions per month (avg/yr):

|   month |   periurban_ameenpur |   rural_mahabubnagar |   urban_durgam_cheruvu |
|--------:|---------------------:|---------------------:|-----------------------:|
|       1 |                  6   |                  6   |                    6   |
|       2 |                  6   |                  6   |                    6   |
|       3 |                  6.3 |                  6.3 |                    6.3 |
|       4 |                  6.7 |                  6.7 |                    6.7 |
|       5 |                  6.3 |                  6.3 |                    6.3 |
|       6 |                  6.7 |                  6.7 |                    6.7 |
|       7 |                  7   |                  7   |                    7   |
|       8 |                  6.7 |                  6.7 |                    6.7 |
|       9 |                  5.7 |                  5.7 |                    5.7 |
|      10 |                  6.7 |                  6.7 |                    6.7 |
|      11 |                  6.7 |                  6.7 |                    6.7 |
|      12 |                  6.3 |                  6.3 |                    6.3 |

Usable (>=90 % clear) acquisitions per month (avg/yr):

|   month |   periurban_ameenpur |   rural_mahabubnagar |   urban_durgam_cheruvu |
|--------:|---------------------:|---------------------:|-----------------------:|
|       1 |                  4.7 |                  4.3 |                    4.3 |
|       2 |                  5.7 |                  6   |                    5.7 |
|       3 |                  6   |                  5   |                    5.7 |
|       4 |                  6   |                  5   |                    5   |
|       5 |                  3.3 |                  3.7 |                    3.3 |
|       6 |                  1.3 |                  1.3 |                    1.7 |
|       7 |                  0   |                  0   |                    0   |
|       8 |                  0   |                  0.7 |                    0   |
|       9 |                  0.3 |                  0.3 |                    0.3 |
|      10 |                  1.7 |                  1.7 |                    1.3 |
|      11 |                  3.7 |                  3.7 |                    3.3 |
|      12 |                  3.3 |                  2.7 |                    3.3 |

## 3. Calendar months (2023-2025) with ZERO usable observations

- **urban_durgam_cheruvu**: 2023-07, 2023-08, 2023-11, 2024-07, 2024-08, 2024-09, 2025-06, 2025-07, 2025-08, 2025-09, 2025-10
- **periurban_ameenpur**: 2023-07, 2023-08, 2023-09, 2024-07, 2024-08, 2025-07, 2025-08, 2025-09, 2025-10
- **rural_mahabubnagar**: 2023-07, 2023-09, 2024-07, 2024-08, 2025-06, 2025-07, 2025-09, 2025-10

## 4. Scene-level cloud < 20 % vs AOI-level usable (all AOIs, 2023-2025)

| scene_ok   |   False |   True |
|:-----------|--------:|-------:|
| False      |     345 |     36 |
| True       |      35 |    277 |
