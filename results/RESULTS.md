# Results

Timer resolution in this environment: **41.7 ns**. Each row is the median of 3 runs × 500k round trips.

## Transports (pinned, default scheduler, quiet host)

| transport / wait | p50 | p99 | p99.9 | p99.99 | max |
|---|---:|---:|---:|---:|---:|
| futex/spin | 125 ns | 167 ns | 250 ns | 3,807 ns | 22.3 µs |
| spsc/spin | 167 ns | 293 ns | 417 ns | 11.3 µs | 144.5 µs |
| spsc/block | 333 ns | 459 ns | 583 ns | 7,295 ns | 44.1 µs |
| eventfd/spin | 795 ns | 919 ns | 3,423 ns | 10.9 µs | 47.5 µs |
| pipe/spin | 919 ns | 1,335 ns | 3,711 ns | 14.7 µs | 38.5 µs |
| unix/spin | 1,127 ns | 1,295 ns | 4,127 ns | 11.5 µs | 113.8 µs |
| udp/spin | 1,463 ns | 1,583 ns | 5,695 ns | 12.6 µs | 29.0 µs |
| futex/block | 11.0 µs | 21.5 µs | 37.1 µs | 85.0 µs | 580.0 µs |
| eventfd/block | 11.4 µs | 24.1 µs | 47.4 µs | 104.4 µs | 1063.2 µs |
| pipe/block | 11.6 µs | 24.3 µs | 45.1 µs | 97.8 µs | 486.4 µs |
| unix/block | 12.1 µs | 27.3 µs | 55.0 µs | 126.0 µs | 1485.0 µs |
| condvar/block | 12.1 µs | 25.2 µs | 48.6 µs | 113.7 µs | 2000.3 µs |
| udp/block | 13.1 µs | 27.1 µs | 48.9 µs | 114.2 µs | 1286.0 µs |

![transports](transports.png)

## Tuning ladder

Each step adds to the previous one. *Noisy* = stress-ng CPU + cache thrash on every other CPU.

### futex/block

| host · step | p50 | p99 | p99.9 | p99.99 | max |
|---|---:|---:|---:|---:|---:|
| quiet · default | 11.8 µs | 25.0 µs | 47.4 µs | 100.9 µs | 1118.7 µs |
| quiet · pinned | 11.6 µs | 23.9 µs | 45.3 µs | 96.3 µs | 769.6 µs |
| quiet · pinned+fifo | 11.3 µs | 24.3 µs | 51.2 µs | 120.8 µs | 291.2 µs |
| quiet · pinned+fifo+mlock | 11.0 µs | 20.9 µs | 38.4 µs | 91.6 µs | 419.1 µs |
| noisy · default | 1,167 ns | 2,335 ns | 10.9 µs | 219.1 µs | 6498.6 µs |
| noisy · pinned | 20.0 µs | 65.3 µs | 454.7 µs | 2129.9 µs | 16586.3 µs |
| noisy · pinned+fifo | 20.9 µs | 79.4 µs | 659.5 µs | 3178.5 µs | 20847.6 µs |
| noisy · pinned+fifo+mlock | 22.5 µs | 122.4 µs | 2023.4 µs | 6881.3 µs | 52639.6 µs |

### spsc/spin

| host · step | p50 | p99 | p99.9 | p99.99 | max |
|---|---:|---:|---:|---:|---:|
| quiet · default | 167 ns | 250 ns | 293 ns | 5,823 ns | 14.8 µs |
| quiet · pinned | 167 ns | 250 ns | 293 ns | 6,399 ns | 16.2 µs |
| quiet · pinned+fifo | 167 ns | 250 ns | 293 ns | 6,335 ns | 18.3 µs |
| quiet · pinned+fifo+mlock | 167 ns | 250 ns | 293 ns | 6,239 ns | 26.6 µs |
| noisy · default | 125 ns | 417 ns | 501 ns | 28.4 µs | 4090.2 µs |
| noisy · pinned | 250 ns | 417 ns | 543 ns | 24.7 µs | 5214.5 µs |
| noisy · pinned+fifo | 293 ns | 417 ns | 667 ns | 51.2 µs | 7868.2 µs |
| noisy · pinned+fifo+mlock | 293 ns | 417 ns | 543 ns | 27.9 µs | 4983.2 µs |

### udp/block

| host · step | p50 | p99 | p99.9 | p99.99 | max |
|---|---:|---:|---:|---:|---:|
| quiet · default | 1,375 ns | 1,543 ns | 6,559 ns | 14.2 µs | 58.0 µs |
| quiet · pinned | 13.0 µs | 27.0 µs | 48.1 µs | 102.4 µs | 1293.6 µs |
| quiet · pinned+fifo | 12.7 µs | 25.6 µs | 47.4 µs | 104.4 µs | 414.8 µs |
| quiet · pinned+fifo+mlock | 12.9 µs | 28.4 µs | 53.8 µs | 121.3 µs | 2291.8 µs |
| noisy · default | 2,751 ns | 6,015 ns | 28.7 µs | 528.4 µs | 6220.5 µs |
| noisy · pinned | 28.7 µs | 161.8 µs | 1409.0 µs | 4882.4 µs | 11078.8 µs |
| noisy · pinned+fifo | 26.8 µs | 119.3 µs | 1130.5 µs | 3817.5 µs | 25456.6 µs |
| noisy · pinned+fifo+mlock | 28.2 µs | 160.8 µs | 1335.3 µs | 4816.9 µs | 11002.9 µs |

![ladder](ladder.png)

## Core-to-core round trip (SPSC, spin, batched ×100)

min 108 ns · median 134 ns · max 174 ns across 90 ordered pairs.

![heatmap](heatmap.png)

