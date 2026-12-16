# v8f · H4 单机调优负载

单机 256 个原生 Claude Code 任务，DeepSeek-V4.1-Flash-1214，沿用 v8c 的提示词、工具、渲染器和镜像 `codemotion:v8c-fps`。上下文 262,144，单次输出 32,000，自动压缩窗口 230,144，effort 为 ultracode。沿用原视频、完整时长和帧率。

首次在 H4 的 `exp/v8f` 运行 `python3 -Bu prepare.py`。按种子 20261217 打乱分片，每个分片只取一条新片，核对 v8a、v8b、v8d 和 v8e 的历史清单。v8c 检查片段属于 v8b。已有 v8f 清单只读复核。当前 1,500 条新片段，合计 14,676.669 秒、401,737 帧。

`python3 -Bu start.py plan` 检查预算和路径。分别启动一个 `python3 -Bu start.py watch` 和一个 `python3 -Bu start.py run`。启动前确认 8 个 rank、网关、上下文和每卡 128 GiB HiCache。请保留 `umask 077`，同一个批次不可重复启动。所有数据都在 `data/deepseek-v41-flash-1214/v8f`。运行日志对应 `h4-run.log` 和 `h4-watch.log`，清单位于 `h4/items.jsonl`。

每 32 条选取一条，共 47 条留样。留样保留工作区、完整请求索引及压缩的报文，可用 v8c 的 wire.py 检查。其他任务只保留最近三次成功调用的报文和异常证据，成功后由原生完成清理器保留成片及状态记录，失败和未完成的工作区保留。状态库、任务日志和成片均位于 `h4/claude_code/deepseek-v4.1-flash`。调优汇总只用状态和匿名计数，不导出请求头、视频或原始会话。

## H4 网关对照

2026-12-16 16:28 UTC 在一次原生管理器重新接管后开启 `python3 -Bu start.py run --gateway-pair`，保留并接管首批 256 个任务。原有容器及抓包代理继续走 18105。新建代理按输入清单行号交替使用 18114 和 18115，观测记录见 h4-run.log 中的 `v8f route`。两个进程均为同一网关镜像、本机同一 1214 引擎，使用 H4 Docker 网桥监听。18115 启用 8 GiB、65,536 项的图片预处理结果缓存。

19:17 UTC 管理器再次接管 256 个任务，已在运行的会话保持原端口。此后启动使用 `python3 -Bu start.py run --gateway-cache`，将新任务分给开启相同图片缓存的 18116 和 18115。启动次序和测量脚本见 deepseek-infra-opt 的 `exp/agent-v8f`。需恢复管理器时，使用相同清单和数据库，保留所有仍有活跃任务的网关。已有进程运行时不要重复启动。
