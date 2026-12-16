# v8e · 131,072 上下文的完整采集

复用 v8d 两份各 1,500 条的输入清单和原有分配顺序。更换任务 ID 前缀，启动全新会话。每台机器运行 256 个 Claude Code 任务，工具和渲染器沿用 `codemotion:v8c-fps`。模型为 DeepSeek V4.1 Flash 1214，引擎和客户端窗口 131,072，自动压缩窗口 100,000，最大输出 31,072，effort 为 ultracode。

在 `exp/v8e` 运行。首次在 H4 执行 `python3 -Bu start.py prepare`，只生成新清单。H4 用 `python3 -Bu start.py watch` 在共享盘本机压缩两台的抓包。两侧分别执行 `python3 -Bu start.py plan` 检查配置，再执行 `python3 -Bu start.py run`。每个角色保持单实例。启动器等待引擎和网关就绪并核对窗口和 HiCache。已有运行中的任务不得重复启动。

数据根目录为 `data/deepseek-v41-flash-1214/v8e/`。两台的运行日志和压缩日志分别为 `h4-run.log`、`h5-run.log`、`h4-watch.log`。每台的产物在 `{h4,h5}/claude_code/deepseek-v4.1-flash/`。

- `meta/manifest.jsonl`、`batch_log.jsonl` 和 `run/` 记录输入、输出、状态、尝试和本次配置。
- `workspace/` 包含原生会话和场景，`whitebox/` 保存交付视频。保留工作区，沿用移除可再安装 node_modules 的设置。
- `trace/` 和 `wire-store/` 共同保存请求日志和报文。关闭滚动丢弃，压缩器逐条提交，可用仓库内 v8c 的 wire.py 还原。抓包压缩时原始文件会在写入验证后清除，不要只复制其中一个目录。
- H4 的调度库在产物目录，H5 的调度库在 H5 本地 `~/.local/state/codemotion/v8e/h5/batch_state.sqlite3`，两边导出的人可读清单都在共享盘。恢复运行需保留调度库和同一份输入清单。

## 停批快照

2026-12-16 23:53 北京时间停止两端调度。约 4 小时 59 分钟共交付 103 条，H4 为 47 条，H5 为 56 条，合计平均 20.7 条/小时。最后一小时 H4 完成 6 条，H5 完成 15 条。剩余 2,383 条未派发，512 条因停批可续跑，另有 2 条因 HTTP 400 留待处理。这两条末轮实际输入分别为 110,178 和 108,244 token，申请输出 31,072，均已超出引擎 131,072 的容量。两种上下文对照见[首小时测量](../v8f/CONTEXT.md)。

`v8e/training-index/completed.jsonl` 只收录真实完成且输出文件存在的条目。`excluded.jsonl` 保存其余条目的状态。全部 103 条成片帧数一致，时长最大偏差 0.001333 秒，源片、场景、会话、请求索引与压缩报文均可定位。`aligned-complete.jsonl` 包含 23,564 次 HTTP 交换的覆盖统计，全部 103 条通过报文关联检查。其中 95 条的帧率分数也完全相同，95 条从未出现中断响应，两个条件均满足的有 88 条。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/v8d
batch=../../data/deepseek-v41-flash-1214/v8e
python3 - "$batch/training-index/aligned-complete.jsonl" <<'PY'
import json,sys
for line in open(sys.argv[1]):
    item=json.loads(line)
    if item["same_fps"] and not item["incomplete_responses"]:
        print(item["id"],item["whitebox"])
PY
```

新批次停派并完成状态导出后，可执行 `python3 -B inventory.py --stopped "$batch"`，再执行 `pair_views.py` 与 `trace_view.py`。有运行中任务时会拒绝生成，已有索引保持不变。筛选出的 v8e 项与 v8b 的 SFT 数据相互独立。
