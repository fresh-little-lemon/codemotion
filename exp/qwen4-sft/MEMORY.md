# Qwen4 256K 训练的主机内存与计时

## H5 旧任务，2026-12-17

镜像 `lwm-swift:qwen4-validated-deps-261208`，旧输出 `v0-20261217-011055`，训练计划 `v8b-final`。第 80 步进入验证时出现主机内存压力。01:49:25 UTC 可用内存约 56 GiB，交换区已满，memory PSI full 的 10 秒值约 24.6%。01:56:58 UTC 可用量降到 44.48 GiB。期间容器 shmem 恒为 1281195900928 字节。01:58:57 UTC 容器退出，退出码 137，Docker OOMKilled=false，内核 oom_kill=0。01:59:30 时固定页净计数归零。

- `/proc/vmstat` 的 `nr_foll_pin_acquired - nr_foll_pin_released` 为 312791560 个 4 KiB 页，即 1193.205 GiB，和容器 shmem 相差 408 页。每个训练主进程 `RssShmem` 149.15 GiB。rank 0 中 `/dev/zero (deleted)` 映射的 PSS 与 RSS 一致，`/dev/shm` 文件系统实际仅用 7.8 GiB。不能按 Mlocked 判断 CUDA 固定页总量。
- 通过 train 和 held 两代 DataLoader worker 在 fork 时分别继承的映射 inode，区分首次加载、正式训练和验证的主机分配。worker 的匿名堆存在写时复制。验证进程样本 RSS 58.26 GiB，PSS 12.10 GiB，单个进程私有脏页从 2.51 GiB 增至 3.11 GiB。原配置在 8 个 rank 上各有 4 个训练和 4 个验证 worker。
- `torch/include/ATen/core/CachingHostAllocator.h` 采用 2 的幂向上取整并保留可复用页。基础 61.498 GiB/rank 包含 PLE 表、CPU 优化器及 FP32 主权重暂存等。验证时 CUDA 固定页总量保持不变，同一时段新增内存主要是匿名页。数据符合多种分配桶的历史峰值并存，现有证据无法排除更长期的其他泄漏。

| 每 rank 分配 | 大小 | 依据 |
| --- | ---: | --- |
| 首个训练 worker 创建前 | 61.498 GiB | fork 继承的 8657 个映射 |
| 训练激活 | 60.75 GiB | 40 层 × 注意力和专家两处，加 1 个 PLE。81 个 512 MiB 加 81 个 256 MiB |
| 图片预取估计 | 25.75 GiB | 同时 8 个预取加当前一包。256、512、1024、2048、4096 MiB 五档分别达到 1、5、9、5、1 个 |
| 其余小块 | 0.152 GiB | 训练时新增的 2、4、8 MiB 桶 |
| 验证创建 worker 后 | 1 GiB | 额外一个 1024 MiB 桶 |

全量 8435 包中仅 2 包的 BF16 残差落到 256 MiB 桶。使用旧训练 `data_seed=42` 和镜像的实际采样器复原，首个短包出现在第 51 步第 1 个微批，共 122247 token。满长残差为 262144 / 8 × 4 × 2048 × 2 字节，恰好 512 MiB。激活和图片的预计计数相加，与训练阶段实测的 82、86、9、5、1 个大桶逐档一致。各桶归因是基于尺寸与时序的推断，未追踪每个分配调用栈。

`sampler_replay.py` 在训练镜像中运行。输入为本轮的 `runs/<tag>`，默认按数据种子 42 复原一轮，`--steps 80` 仅控制诊断打印的前缀。步号和微批从 1 起，包和记录行号从 0 起。旧任务前 400 包覆盖 473 行、94792045 输入 token 和 44519813 标签，实测吞吐为 3084.8 输入和 1448.8 标签 token/s。每步平均 384.11 秒，优化器平均 6.37 秒。去首步后步时与总长度、长度平方和及图片 token 数的相关系数分别为 0.55、0.57、0.18，不能由这些相关性单独判断阶段耗时。

## 低内存插件

将 `memory.py` 加到 Swift 的 `--external_plugins` 列表，与 `q4_runtime.py` 同目录。建议显式记录 `--dataloader_num_workers 1 --dataloader_pin_memory false --dataloader_prefetch_factor 1 --dataloader_persistent_workers false`。插件最多使用 1 个训练 worker，验证在主进程读取，避免等优化器内存就绪后再次 fork。

插件只在 `mcore_bridge.model.gpts.qwen4_exp` 的 `save_on_cpu(pin_memory=True)` 下，将 TP8、SP 对应的 BF16 四路残差放入 512 MiB 统一大小的主机存储。复制仍只覆盖原张量，生命周期和非阻塞传输的事件仍由原分配器管理。其它形状沿用原实现。`Q4_UNIFORM_PINNED=0` 可停用该策略。旧负载预计节省 8 × (20.25 + 26.75) = 376 GiB 固定内存，另有更少的 worker 私有页。实际收益需通过新训练核实。观察 `q4-loader` 与 `q4-memory` 日志，检查首次更新是否记录约 405 次残差复制，并区分 `pinned_reserved_mib`、`pinned_active_mib` 和可复用量。

## 分阶段计时

`memory.py` 自动加载同目录 `q4_timing.py`。可用 `Q4_TIMING=0` 关闭。每个 rank 各写 `timing-rankN.jsonl`。只保留数字和非敏感长度，CUDA 事件在已有训练流程自然完成后查询，不新增同步或集合通信。使用 `python3 timing_report.py <版本目录> --start 2 --stop 10` 汇总指定区间。

- `wall_s` 是一轮 `train_step`，不含之后的验证、导出和日志。`host_s` 为主机计时，`stream_s` 为流上两个事件间隔，可能包含主机提交的空隙，不能解释为 GPU 内核忙时。
- `mean_update_s` 先合计每步全部微批，`mean_call_s` 计算单次调用。DP1 仅汇总 rank 0 的 token 量，其余 7 个 rank 用于比较时间差和批次元数据。旧配置每步 5 包。对照 `complete_microbatches` 和成功更新标记。
- 前向包含 `get_batch`、`vision_embed` 和 `loss_head`。`get_batch` 减 `prepare_batch` 可估计读取等待。反向含重算。`finish_grads` 包括既有同步及清理，内部 `grad_finalize` 计量梯度归并调用。不同层级和重叠通信不能直接累加。

H5 证据在 `exp/qwen4-sft/runs/memory-audit/`。原始数值有 `h5-eval-015208.log`、`h5-eval-015519.log`、`after-stop.log`、`first400.jsonl`、`order-pin-buckets.log`、`packing-high-water.log` 和 `step-analysis.log`。镜像 CPU 验证见 `test-memory.log`、`test-timing-summary.log`、`cpu-swift-timing.log`，覆盖原生采样器及加载器、缩放的 BF16 长短激活和梯度、5 次微批计时与事件推迟读取。以上未将 CPU 验证视为 GPU 实测。
