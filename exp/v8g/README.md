# v8g H4 白模调优负载

在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/v8g` 运行。产物均在 `../../data/deepseek-v41-flash-1214/v8g`。复用 CodeMotion 仓库内的 v8c CLI、同一镜像和 v8d 预算函数，不修改旧批次源码。

## 数据和执行配置

- 素材取自 `/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800/selected/`，种子 20261218，按 1,500 个不同分片各取一个文件。FFprobe 在 CPU 容器读取实际帧率、总帧数和时长。
- 清单 `h4/items.jsonl` 有 1,500 条，合计 15,648.465 秒、429,153 帧。与 v8a、v8b、v8d、v8e、v8f 清单的 7,501 个历史素材标识零重合。按 selected 目录索引核对，来源覆盖 1,426 个原片，其中 709 个原片的其他片段曾用于旧批次。该清单用于性能实验，不能直接代替按原片分隔的留出集。
- 使用 `codemotion:v8c-fps`（镜像 ID 前缀 `b21319a21a9b`），原生 Claude Code、ultracode、原有 goal 和媒体工具。原片只读挂载，保留帧率和时长。上下文 262,144，自动压缩 230,144，单次输出上限 32,000。
- 上限与目标并发同为 256。清单从第 1 条开始交替分到 H4 的 18116 与 18115 两个图片缓存网关，各 750 条。启动前检查 8 个引擎 rank、每卡 128 GiB HiCache、网关和实际容器配置。
- 从第 1 条开始每 32 条完整留样一次，合计 47 条。保留工作区、原始请求索引及可无损恢复的压缩报文。其余任务保留最近 3 次成功调用和异常记录，完成后按 v8f 规则保留输出视频及调度状态。未完成任务保持可恢复。

## 持续供数和独占测量

在 H4 的本目录运行。一次性交班与循环控制器共用一把锁，同一时间只能存在一个。迁移到循环前，先确认旧交班入口已退出，且没有独立 v8g 批次。

```bash
d=../../data/deepseek-v41-flash-1214/v8g
python3 -Bu cycle.py status
umask 077
nohup python3 -Bu cycle.py run --apply --exclusive-seconds 600 >> "$d/cycle.log" 2>&1 </dev/null &
```

`status` 只读。循环接管旧 v8f 的完成检查，复用原退役逻辑，之后仅管理自己创建的 v8g 批次。每批沿用 `v8g/h4/items.jsonl`、`v8g/h4/claude_code/deepseek-v4.1-flash/batch_state.sqlite3`、`v8g_` 加 20 位十六进制后缀。监控程序每次重新打开当前状态库，并读取 `control/state.json` 的 `batch`、`epoch` 和 `repeat`。切批瞬间目录会短暂不存在，统计不同批次时分别重置计数差。

### 测单请求

首批和每次换批都会等待本批以外的调优请求完成。确认四个网关没有在飞请求、八个引擎 rank 没有运行或排队请求，才原子写入 `$d/control/exclusive.json`。它包含 `id`（32 位十六进制）、`batch`、`epoch`、`repeat`、`ready_at` 和 `phase=exclusive`。收到新窗口时，指定的测试进程使用同一个 ID 认领和释放。

```bash
id=$(python3 -Bc 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$d/control/exclusive.json")
python3 -Bu cycle.py claim --id "$id"
# 认领成功后运行单请求试验。测试结束或出错都需释放原 ID。
python3 -Bu cycle.py release --id "$id"
```

在测试程序中用 `finally` 释放。超时只对无人认领的窗口生效，默认值 0 表示一直等待。认领后仅接受匹配 ID 的释放命令。若测试进程退出，管理员可检查现场后手工释放同一 ID。控制器再次等待引擎空闲才结束窗口，回执放在 `control/windows/<id>.json`。控制器只管理本批派发，无法阻止其他独立客户端自行向 API 发请求。

### 暂停、恢复与数据轮换

`python3 -Bu cycle.py pause` 停止派发新任务，保留已有容器。`python3 -Bu cycle.py resume` 解除人工暂停。数据盘低于 1,024 GiB、Docker 所在文件系统低于 50 GiB、主机出现其他 GPU 计算进程、引擎未就绪或缓存网关不可用时，新任务也会暂停，恢复正常后继续。保留原来的 256 并发目标，按启动间隔逐个派发。控制器中断时，重新执行原循环命令即可继续。同一条任务从原来的工作区恢复。任务被标为 blocked 时先排查原因，控制器不会越过失败任务清理数据。

批次从 `batch-000001` 开始。第一轮排除 v8a 至 v8f 已用切片，在本轮内按完整文件标识去重。每批最多 1,500 条，末批尽量保留至少 256 条。全部候选用完后才以新随机顺序开始下一轮，`epoch` 加一且 `repeat=true`，比较吞吐时单列重复素材。

`cycle.log` 记录交班与健康状态，`h4-run.log` 记录当前白模任务。整批完成后，仅在独占锁、容器与挂载检查、所属标识、清单和任务库逐项匹配后，将活动目录原子改名到 `history/<batch>/h4/`。保留原清单、状态库、任务索引、批次日志及标有事故证据的轨迹。清理范围只含该批成功完成的调优 ID 及对应工作目录和生成物。归档根目录另有 `done.json`、`retired.json` 和 `h4-run.log`。脚本不轮换训练数据。

## 一次性交班（与循环二选一）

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
