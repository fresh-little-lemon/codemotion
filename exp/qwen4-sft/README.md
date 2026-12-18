# H5 上的 Qwen4-35B-A3B 全参 SFT

在 H4/H5 共享目录 `/data/data1/lwm_workspace/gsy/codemotion` 工作。训练在 H5 上执行，H4 可读取权重和独立留出集。v2 使用 [整条轨迹和压缩分支](../../src/codemotion/trajectory/WHOLE_WINDOWS.md)，原训练记录保留。

## 正在运行的实验

| 项目 | v2 实际值 |
| --- | --- |
| 实验 | [v2-20261217-161448](https://swanlab.cn/@3d-code-gen-cogevol/codemotion/runs/0zmpbp8p)，2026-12-17 16:14 北京时间启动 |
| 容器 | `codemotion-q4-v8b-v2-full-20261217T081424Z`，镜像 `lwm-swift:qwen4-validated-deps-261208`，ID 前缀 `29619209b00c` |
| 数据 | `data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2/` |
| 控制文件与日志 | `exp/qwen4-sft/runs/v8b-v2/` |
| 权重与日志 | `output/v8b/v2-20261217-161448/` |
| 基座 | `/data/data1/lwm_workspace/public/models/Qwen4-35B-A3B`，从原权重开始 |
| 参数范围 | BF16，全量语言模型训练，冻结视觉塔、对齐层和常驻 CPU 的 n-gram 表，关闭 MTP |
| 并行 | 8×H800，TP 8、EP 8、PP 1、CP 1、DP 1，开启序列并行 |
| 序列和打包 | 262,144 token，padding-free，13,231 条样本组成 11,985 个包，最大包 262,140 token |
| 批量 | 微批 1，每步 5 包，每个包容纳 1 或 2 条完整样本，共 1 轮 2,397 步 |
| 优化器 | Adam，梯度裁剪 1，权重衰减 0.01，优化器状态卸载至 CPU |
| 学习率 | 峰值 3e-5，预热 5%，余弦衰减至 1e-7 |
| 导出 | 每 240 步及最后一步导出 safetensors，保留最近 2 份。同步保存，省略优化器状态 |
| 评测 | 不传验证数据，`split_dataset_ratio=0`，`eval_steps=0`，`eval_iters=0`。319 条留出数据供 H4 单独使用 |

## 查看进度和检查点

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/qwen4-sft
export Q4_TAG=v8b-v2
version=v2-20261217-161448
python3 -B status.py "$version" --tag "$Q4_TAG"
docker logs --tail 40 "$(cat "runs/$Q4_TAG/full/latest.cid")"
tail -n 2 "runs/$Q4_TAG/$version.progress.jsonl"
```

`optimizer.updated` 是实际参数更新数，`step` 是 Swift 日志中的最大步号。启动后查看 `packing checked train 11985 13231 True`，并确认没有验证集加载记录。观察进程每分钟读取一次，只在状态变化时追加，训练退出后自动结束。若观察进程中断，使用 `python3 -B status.py "$version" --tag "$Q4_TAG" --follow` 恢复。

H4 读取 `output/v8b/$version/checkpoint-<步号>/`。等 `status.py` 返回的 `index_matches` 为 true，再用该检查点评测。每份权重约 104 GiB，轮换时会短暂同时存在三份。需要长期保留某一份时须在轮换前另存。导出的权重适合推理或初始化后续训练，无法恢复优化器动量。

## 重新准备和启动

数据准备请使用[当前导出流程](../../src/codemotion/trajectory/WHOLE_WINDOWS.md)。[compact_audit.sh](compact_audit.sh) 在 H4 上按同一镜像和模型模板进行 CPU 编码。已启动的训练标签不可覆盖。复用已有标签的完整缓存前，核对 `fit.json` 中的路径、大小、修改时间和模型配置。新数据要选新标签。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/qwen4-sft
export Q4_TAG=${NEW_RUN_ID:?use the prepared run tag}
export Q4_DATA=${NEW_TRAINING_DIR:?use the measured training directory}
bash launch.sh full --dry-run
bash launch.sh full
```

`launch.sh` 校验训练缓存和完整包索引。私有模板和框架适配文件由管理员放在 `.private/infra/`，挂载位置见 [env.sh](env.sh)。[train_only.py](train_only.py) 生成本轮独立副本，使旧适配层在没有验证集时只检查训练包。启动命令、CID 和原始日志在 `runs/$Q4_TAG/full/`。新训练由 ms-swift 自动分配 `vX-时间戳` 版本号。

## SwanLab

本轮用独立上传容器 `cm-metrics-v2-20261217-161448`。新的训练出现 `args.json` 后执行一次 `bash metrics.sh <版本名>`。私有凭据仅以只读文件挂入上传容器，训练容器不接触凭据。远端日志只包含训练设置、启动和检查点事件、每步数值。Swift 原始日志可能带有样本正文，因此保留在服务器。

- `train` 记录 loss、梯度范数、学习率、MoE 辅助损失、进度和优化器更新标记。
- `throughput` 和 `data` 按完整微批统计 token、监督 token、图片、样本数和当前步执行时间。TP 8 的八份日志对应同一批，使用 rank 0 计数一次。
- `timing` 记录前向、反向、视觉编码、梯度同步、数据获取和优化器耗时。视觉编码位于前向内部，不能直接相加。
- `system` 包含 Swift 的显存和累计平均步时。原生系统监控每 15 秒采集硬件数据。上传容器与训练容器分离，进程级统计不能直接解释为训练进程开销。

`swanlab-<版本>/sent.json` 记录 SDK 收到的步数。可用 [swan_verify.py](swan_verify.py) 只读确认云端日志和标量序列，不打印日志正文或凭据。v1 的上传器关闭了终端和硬件采集，云端只有 7 条自定义序列。v2 已读回首两步的 25 条自定义序列、原生系统指标和 INFO 日志。

## 训练记录

后续优化优先看 [v2 训练加速研究](QSA_OPTIMIZATION.md)。文中记录了 H5 的八卡实测基线、稀疏注意力的重复计算、缓存与分工方案、精度验收方法和只读复算命令。

v0 结束于 80 步。v1 恢复了包括失败工具和并行调用在内的 19,158 个监督目标，按要求在第 51 次更新后停止，未发生显存溢出。v2 延续原有效工具监督，合并重复前缀并加入摘要目标。详细数据和方法见 [模板审核](COMPACT_AUDIT.md)、[内存分析](MEMORY.md) 和 [性能分析](PERFORMANCE.md)。
