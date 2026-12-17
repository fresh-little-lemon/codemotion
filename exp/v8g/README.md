# v8g H4 白模调优负载

在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/v8g` 运行。产物均在 `../../data/deepseek-v41-flash-1214/v8g`。复用 CodeMotion 仓库内的 v8c CLI、同一镜像和 v8d 预算函数，不修改旧批次源码。

## 数据和执行配置

- 素材取自 `/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800/selected/`，种子 20261218，按 1,500 个不同分片各取一个文件。FFprobe 在 CPU 容器读取实际帧率、总帧数和时长。
- 清单 `h4/items.jsonl` 有 1,500 条，合计 15,648.465 秒、429,153 帧。与 v8a、v8b、v8d、v8e、v8f 清单的 7,501 个历史素材标识零重合。按 selected 目录索引核对，来源覆盖 1,426 个原片，其中 709 个原片的其他片段曾用于旧批次。该清单用于性能实验，不能直接代替按原片分隔的留出集。
- 使用 `codemotion:v8c-fps`（镜像 ID 前缀 `b21319a21a9b`），原生 Claude Code、ultracode、原有 goal 和媒体工具。原片只读挂载，保留帧率和时长。上下文 262,144，自动压缩 230,144，单次输出上限 32,000。
- 上限与目标并发同为 256。清单从第 1 条开始交替分到 H4 的 18116 与 18115 两个图片缓存网关，各 750 条。启动前检查 8 个引擎 rank、每卡 128 GiB HiCache、网关和实际容器配置。
- 从第 1 条开始每 32 条完整留样一次，合计 47 条。保留工作区、原始请求索引及可无损恢复的压缩报文。其余任务保留最近 3 次成功调用和异常记录，完成后按 v8f 规则保留输出视频及调度状态。未完成任务保持可恢复。

## v8f 自然结束后交班

在 H4 的工作目录执行。默认只读，返回 `phase`、旧任务数、活跃尝试、相关容器数、管理器与抓包进程锁、已有交班进程 PID。检查不会创建守护任务。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/v8g
umask 077
d=../../data/deepseek-v41-flash-1214/v8g
python3 -Bu handoff.py
```

下列命令会在 v8f 自然收尾后不可逆地清理该批测试产物，并交给 `start.py run` 启动 v8g。只需执行一次。

```bash
nohup python3 -Bu handoff.py --apply >> "$d/handoff.log" 2>&1 </dev/null &
tail -n 15 "$d/handoff.log"
```

交班脚本默认每 30 秒检查一次，仅在状态变更时记录快照。1,500 条均成功且无活跃尝试、容器、相关挂载，旧管理器已释放锁后，检查引擎和网关，核实旧留样的最后一条请求已写入压缩报文库。旧抓包进程不会自行退出，交班脚本通过 PID 文件描述符仅停止匹配的这一进程。复核两把锁都可独占后，调用 `retire_v8f.py --apply`，随后再次核对旧产物清单。独立审阅、事故标记、状态库和运行日志继续保留。

`handoff.lock` 只允许一个交班进程等待。启动前写入 `handoff-started.json`，统一进程 PID 进入管理器，日志切至 `h4-run.log`。该记录表示已交给启动命令，实际成功以管理器日志和数据库为准。已有启动记录、已有 v8g 状态库或活跃管理器时不重复派发。若启动后运行中断，核实现场再用下方直接启动命令恢复管理器。v8g 内置抓包线程，不单独启动 watcher。

服务端上下文容量允许大于或等于 262,144。H4 的 1,048,576 上下文引擎可承载本批，Claude Code 仍使用 262,144 预算。

## 预检与直接启动

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/v8g
umask 077
python3 -Bu prepare.py
python3 -Bu test_v8g.py
python3 -Bu start.py check
```

已有清单只读复核。`check` 不提交模型请求。2026-12-17 已在 H4 通过上述检查。批次运行需另执行下列命令。

```bash
d=../../data/deepseek-v41-flash-1214/v8g
nohup python3 -Bu start.py run >> "$d/h4-run.log" 2>&1 </dev/null &
tail -n 20 "$d/h4-run.log"
```

管理器内置样本抓包压缩线程，结束时自动完成最后一次扫描并退出。管理器重启仍用同一条命令，沿用原清单和状态库，不改已有代理路由。已运行时文件锁会拒绝第二个管理器。

```bash
db="$d/h4/claude_code/deepseek-v4.1-flash/batch_state.sqlite3"
python3 -B - "$db" <<'PY'
import sqlite3, sys
from pathlib import Path
db=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True)
print(db.execute("select state,count(*) from tasks group by state").fetchall())
PY
```

引擎观测需同时核对任务库路径和 `v8g_` 容器前缀。仅使用旧批次计数会误报零并发。

## 仅清理已完成的旧批次 v8f

`python3 -Bu retire_v8f.py` 默认只读。检查 1,500 个任务全部成功、零活动尝试、管理器退出、没有相关活跃容器、没有额外挂载。通过后，操作者可执行 `python3 -Bu retire_v8f.py --apply`。该命令不可逆，仅针对旧批次清单中的精确任务 ID。

命令会核对旧压缩进程的用户、工作目录、启动参数、输出日志、文件锁，使用 pidfd 停止这一进程。在原管理器和压缩器的独占锁下移除对应的工作区、抓包、压缩报文、目标文本、成片、尝试及暂存目录。保留显式标记的事故证据、`v8f/review/`、原始视频、输入清单、状态库、批次日志和引擎实验记录。清理过程中不会启动 v8g。
