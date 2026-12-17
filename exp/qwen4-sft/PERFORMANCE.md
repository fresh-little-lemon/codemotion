# H5 训练性能和主机内存

2026-12-17，单机 8×H800，镜像 `lwm-swift:qwen4-validated-deps-261208`，TP8、EP8、DP1。计时及内存插件版本 `57f54d6`。旧版本 `v0-20261217-011055` 使用 `runs/v8b-final`，新版本 `v1-20261217-101506` 使用 `runs/v8b-tools`。两版各有 8435 包，同一顺序，每 5 包更新一次。新版补足了工具回合的监督，标签数量有变化。

## 结论

新版验证了主机内存下降。旧版在第 80 步验证期观察到主机固定内存 1193.21 GiB，新版第 2–4 步为 816.03 GiB。新版这段主机可用内存约 616 GiB，memory PSI full 的 10 秒值为 0。两次采样阶段不同，旧任务第 51 步首次遇到小激活桶，验证期间还新建 32 个进程。因此要在新版再次遇到相同数据及验证时继续核对。

前 4 步计时全部写出，8 个 rank 的输入统计逐批一致。新版首步 505.67 秒，包含初始化、首次分配和预热。去掉首步后，余下 15 包的前后向合计约占训练墙钟的 93.5%。取数、梯度归并和优化器没有解释主要耗时。同一输入的三步样本不足以估计长期吞吐变化。

| 第 2–4 步 | 旧版 | 新版 |
| --- | ---: | ---: |
| 原生每步均时 | 378.72 s | 384.44 s |
| 输入 token/s | 3134.6 | 3087.9 |
| 监督 token/s | 1421.2 | 1452.4 |
| 相同长度、图片数及视觉 token 的微批 | 15 | 15 |

这 15 包新版多监督 60,463 个 token。输入吞吐变化 −1.49%，监督吞吐变化 +2.20%。旧版 1–80 步的输入吞吐为 3084.8 token/s，监督吞吐 1448.8 token/s。原生日志含重复 print 回调，按 iteration 去重后，用累计均时乘步号再相减得到单步墙钟。前一步有评估或保存时，原生读数会包含这些开销。

## 每步耗时归因

以下是新版第 2–4 步的 rank 0 均值。一个更新有 5 个微批，表中前后向行已经分别合计 5 次。流事件记录同一执行流上的时间间隔，可能包含主机提交等待和跨流依赖。主机时间表示函数调用耗时。二者均不是独占 GPU 内核时长。计时器在后续步骤查询事件完成状态，不额外发起设备同步。

| 阶段 | 每次更新 | 计量方式 |
| --- | ---: | --- |
| 训练更新总计 | 384.44 s | 主机墙钟，不含之后的验证和保存 |
| 前向 | 145.67 s | 当前 CUDA 流，含取数、视觉和损失头 |
| 反向 | 213.67 s | 当前 CUDA 流，含重算 |
| 梯度收尾 | 4.20 s | 当前 CUDA 流，含原有清理和同步，内部归并调用 0.32 s |
| FP32 主权重暂存与恢复 | 0.75 / 8.44 s | 当前 CUDA 流 |
| 优化器更新 | 9.96 s | 主机墙钟 |
| 取数等待 | 1.10 s | 主机 get_batch 减 prepare_batch，已包含在前向内 |
| 视觉嵌入 | 3.98 s | 当前 CUDA 流，已包含在前向内 |

几乎等长的两个包表现不同。第 2 步第 4 个微批是一条 261711 token 的会话，含 36208 个视觉 token，前后向 88.18 秒。第 4 步第 3 个微批由 131617 和 129686 两条会话组成，共 261303 token，含 46946 个视觉 token，前后向 60.00 秒。15 个微批的前后向耗时与包内各会话长度平方和的 Pearson 相关系数为 0.956，与总长度为 0.586。样本量有限。当前稀疏索引器按会话计算各自的候选块分数，下一步宜在隔离分析中区分 QSA 选块、注意力和重算。此对照不支持直接缩短训练会话。

## 内存与复核

原始映射、FOLL_PIN 页数、分配桶和释放证据在 [MEMORY.md](MEMORY.md)。新版第 1–4 步 rank 0 每步新增 405 次残差复制，分别来自 40 层 × 两个子层与一个 PLE，再乘 5 个微批。第 4 步的 pinned 保留量 104415 MiB，活跃 44595 MiB，缓存可复用 59820 MiB。每 rank 1 个训练数据进程、预取 1 包，验证在主进程加载。数据加载器均关闭页锁定。旧版和新版共用的 PLE、主权重暂存和 CPU Adam 等固定内存仍须保留。

在 H5 项目 `exp/qwen4-sft` 下执行。下列诊断只读原生日志、汇总和数值清单。

```bash
v0=../../output/v8b/v0-20261217-011055
v1=../../output/v8b/v1-20261217-101506
root=runs/v8b-tools/full
job=$(docker inspect -f '{{.Name}}' "$(cat "$root/latest.cid")")
python3 -B performance.py "$v1" --before "$v0" \
  --replay runs/memory-audit/first400.jsonl --log "$root/${job#/}.log" \
  --start 2 --stop 4 --per-micro --host
python3 -B timing_report.py "$v1" --start 2 --stop 4
```

`host_now` 是执行时的主机读数，历史快照见 `runs/memory-audit/v1-paired-2-4.json`。`host_s` 和 `stream_s` 中的 `mean_call_s` 按实际调用次数平均，`mean_update_s` 按更新次数平均。`all_ranks` 应等于已完成的步数，`incomplete`、`skipped`、`nonfinite`、`mismatched` 应为空。数据并行度为 1，计算 token 吞吐时只取一份。

旧版前 400 包的顺序可通过原生镜像的 CPU 路径重建。命令将清单输出到标准输出，不改原文件。

```bash
docker run --rm --network none --pull never --read-only --cpus 1 \
  -e CUDA_VISIBLE_DEVICES= -e NVIDIA_VISIBLE_DEVICES=void -e OMP_NUM_THREADS=1 \
  -v "$PWD:/test:ro" -w /test --entrypoint python3 \
  lwm-swift:qwen4-validated-deps-261208 -B sampler_replay.py runs/v8b-final --steps 80
```
