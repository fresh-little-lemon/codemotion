# CodeMotion 多客户端白模实验

每个 `run.py` 进程只处理一段完整原片，保留工作区、模型报文和原生会话。生产批次的调度、调参和镜像不受影响。命令都在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/harnesses` 运行。

## 运行

OpenCode 新建任务、续跑、环境检查、离线测试和构建统一使用 2.5.1。`opencode` 和 `opencode-v2` 是同一入口，镜像固定为 `codemotion:harness-opencode-v2`，物理目录始终是 `<批次>/opencode-v2/deepseek-v4.1-flash/`。旧 1.x 目录只保留读取、验证和归档能力，不能续跑。

镜像继承 `codemotion:v8c-fps`。只需在 H4 首次构建或升级版本时执行 `bash build.sh`，也可单独执行 `bash build.sh opencode`。`bash build.sh --plan` 只列出构建目标。构建会从公开 npm 仓库获取 CLI，镜像和构建日志都留在 H4。`check_env.py` 检查只读原片、技能、FFmpeg、预检程序、网络和 SwiftShader。`offline` 使用一个本地 HTTP 400 测试端点核验原生配置、失败记录和会话。上述两项均不向模型发请求。

```bash
for cli in codex opencode dsh; do
    python3 -Bu check_env.py "$cli" --run env-demo
    python3 -Bu run.py "$cli" --run offline-demo --mode offline
    python3 -Bu test_limits.py "$cli" --run pressure-demo
done
python3 -B verify.py offline-demo
python3 -Bu test_children.py opencode --run children-demo
python3 -Bu test_catalog.py --run catalog-demo
python3 -Bu test_opencode2.py --run v2-fault-demo --stage failure
python3 -Bu test_opencode2.py --run v2-fault-demo --stage resume
python3 -Bu test_opencode2.py --run v2-pressure-demo --stage pressure
```

`probe` 要求真实模型加载技能、从原片提取并查看首帧、写下视频信息。`whitebox` 使用 v8c 任务正文，调整技能和输出路径，补充精确帧数与时长误差要求。默认取 `v8d/h4/items.jsonl` 第 1 行，用 `--items` 和从 1 开始的 `--row` 选择其他完整原片。对照时给各客户端传同一行和同一批次名。每个批次内同一客户端和原片只允许新建一次。

```bash
python3 -Bu run.py codex --run probe-demo --mode probe --row 1
python3 -Bu run.py codex --run scene-demo --mode whitebox --row 1
python3 -Bu run.py --scaffold opencode-v2 --run scene-demo --mode whitebox --row 1 --storage compact
python3 -B verify.py scene-demo --video
```

如果失败时已绑定原生会话，给原命令加 `--resume` 恢复。脚本检查同一原片、同一窗口、同一会话，使用原镜像 ID，追加轨迹和报文。新镜像不会替换在途任务的依赖。验证未通过时继续同一会话，保留全部目标正文和本次反馈。Codex 原生目标最长 4,000 字符。超长目标先作为完整用户消息发起一轮，再在同一线程设置引用该消息的目标。

## 可恢复的批次

单条命令默认保留原始报文，批次命令默认无损压缩。单条和批次都支持 `--scaffold codex`、`--scaffold opencode` 和 `--scaffold dsh`。不同客户端可共享批次名，各自保存状态。OpenCode 的两个拼写共用同一份调度状态。输入使用 v8d 的完整视频 JSONL，至少提供 `id`、`video`、`duration_s`。任务 ID 在同一清单内必须唯一。`--plan` 遍历全量清单，不启动容器。下例仅使用两条离线测试输入。

```bash
items=../../data/deepseek-v41-flash-1214/harnesses/batch01/items.jsonl
python3 -Bu batch.py --scaffold dsh --run batch-demo --items "$items" --mode offline --plan
python3 -Bu batch.py --scaffold dsh --run batch-demo --items "$items" --mode offline --concurrency 1
python3 -B batch.py --scaffold dsh --run batch-demo --status
python3 -Bu batch.py --scaffold dsh --run batch-demo --resume --concurrency 1
python3 -B verify.py batch-demo
```

正式任务用 `--mode whitebox` 和新批次名，按分配的资源设置 `--concurrency`。不截断清单，不自行限制原生交互轮数。失败进程按 v8c 默认值最多恢复 5 次，等待依次从 60 秒加倍至最多 900 秒。可用 `--max-resumes` 和 `--retry-delay` 调整。交付检查反馈与进程重启分别处理。

用 SIGTERM 或 SIGINT 让调度器停止派发，在途工作进程独立继续。重启用 `--resume`，调度器通过独占文件锁识别存活任务，并接管完成结果。可再加 `--retry-failed` 单独补跑已用完恢复次数的任务。SQLite 状态在 `batch_state.sqlite3`，调度转移记录在 `batch_log.jsonl`，实际清单、固定镜像和参数在 `meta/manifest.jsonl` 与 `run/config.json`。每个工作进程的日志在 `run/<id>.log`。

`--storage compact` 使用 v8c 的 FastCDC、去重和 zstd 存储，只处理已闭合的请求。每条报文写入后逐字节回读，提交后释放已经入库的原始 bin。压缩失败时保留原文并写入 `trace/<id>/log/storage-errors.log`。保存或迁移时须同时保留 `wire-store/`、`trace/` 和 `workspace/`。数据库也包含 Codex 未加输出上限前的请求体、dsh 本地 Files 请求体和回退响应。`--storage raw` 保留全部原始文件。

```bash
export PYTHONPATH="$(realpath ../../env/v8c/libs)"
base=../../data/deepseek-v41-flash-1214/harnesses
db=$base/batch-demo/dsh/deepseek-v4.1-flash/wire-store/v8d_9b18ac5c02991f5575fd.sqlite
python3 -B ../v8c/wire.py check "$db"
python3 -B ../v8c/wire.py restore "$db" "$base/batch-demo/restore-dsh"
```

## 原生行为和差异

| 客户端 | 目标和技能 | 协议及会话 |
|---|---|---|
| Codex 0.178.0 | [App Server](https://developers.openai.com/codex/app-server) 的 `thread/goal/set` 启动原生目标，`.agents/skills` | Responses，`.codex/sessions/**/rollout-*.jsonl` |
| OpenCode 2.5.1 | `opencode-v2` 通过私有服务的 `session.command` 和 `opencode.goal.get` 驱动原生目标，`.config/opencode/skills` | Chat Completions，原生 SQLite、服务事件流和完整会话导出 |
| dsh 0.3.0-rc.3 | [完整 SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/server/README.md) 的 `session/query` 执行 `/goal`，等待 `session.query.completed`，`.dsh/skills` | Messages，`.dsh/sessions/*/<id>/session.v4.jsonl.zstd`，读取所有 zstd 帧 |

三种客户端使用同一模型 `deepseek-v4.1-flash`，H4 网关在 `127.0.0.1:18105`。默认窗口 262,144，输出 32,000，目标压缩阈值 230,144。`--context` 沿用 v8d 的上下文规则，仅用于与实际服务窗口匹配。原生压缩触发依赖各客户端的计数与检查时机。

- Codex 用 [model_context_window 和 model_auto_compact_token_limit](https://developers.openai.com/codex/config-reference)。CLI 没有最大输出配置项，转发时补入 `max_output_tokens`。`trace/<id>/native` 保存原始头字段、请求体和分块传输体，用转发头 `X-CodeMotion-Request` 关联。
- OpenCode 2.5.1 设置 `limit.context`、`limit.input` 和 `limit.output`。可用空间按 [v2 官方配置](https://opencode.ai/docs/compaction) 设为输入上限减去 `compaction.buffer`。
- dsh 设置模型和 [compaction-basic](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/compaction-basic/README.md) 的 `thresholdRatio`、`headroomTokens` 和摘要生成上限。使用镜像内 Node 24.22.3，关闭远端会话日志上传。H4 没有 Files 服务，专用套接字在本机返回 404，触发 [dsh 原生内嵌图片回退](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-deepseek/README.md)。按默认 Files 的 128 MiB 原始容量预留 base64 空间。上传尝试的请求体和本地响应在 `trace/<id>/native/`，计数独立于模型请求。

核对正式镜像中 `@deepseek-ai/dsh-llm-deepseek/src/adapter.ts` 第 112 行，0.3.0-rc.3 的 deepseek-official 每次先尝试 Files，遇到 `FileResolutionFailure` 才改用内嵌图片。该包的 `src/config.ts` 要求上传并发至少 1，超时为正数，重试设为 0 仍会首次上传。没有可保持该协议和原生行为的直接内嵌开关。

H4 的 `dsh-files-observations.json` 统计了 `scene01` 的 421 个本地上传，multipart 请求体 68,669,064 字节，本地回复 35,785 字节，均未转发给引擎。抽取首张图片和第 5 次 Messages 调用中的 base64 解码结果比对，200,818 字节逐字节相同。没有通过人为缩短超时模拟关闭上传。

## 保存与检查

任务容器使用非 root 身份、`--network none`、6 CPU 和 2 GiB 共享内存。容器没有 Docker 端口或套接字，只挂载本条任务的专用模型套接字，代理只允许对应的模型路径。CLI 用 `EMPTY` 作占位。容器内输入、技能、任务正文只读，输出写在 `/home/node/project/results`。原片及工作区均留在 H4。

产物根目录为 `../../data/deepseek-v41-flash-1214/harnesses/<批次名>/<客户端>/deepseek-v4.1-flash/`。

- `goal/<id>.txt` 为实际目标，`workspace/<id>` 包含场景、原生会话、输入配置和渲染日志。新任务沿用 v8c 生产时长容差 0.25 秒，要求原片与成片的实际解码帧数相同。再通过正常解码和非空画面检查后，硬链接到 `whitebox/<id>.mp4`。交付检查不表示视觉相似度已经达标。
- `trace/<id>/log` 记录运行配置、镜像 ID、绑定会话 ID、CLI 标准输出、标准错误、控制输入与失败栈。OpenCode 目标作为命令行参数传入，原文见任务文件。
- `trace/<id>/<id>.jsonl`、同名 `.journal.jsonl` 和 `.wire/` 由 v8c 抓包器写入，保留所有应用层报文和未正常结束的部分。关闭滚动删除。
- `verify.py <批次名>` 在任务停下后读取会话 ID、原生记录、抓包日志和正文，检查会话对应、请求是否有结束记录、正文长度、技能发现和首批请求输出上限。`result` 单独记录成功或失败，`incomplete_responses` 统计未正常结束的响应。
- 加 `--video` 用原镜像断网挂载只读原片和成片，按当前发布标准重新检查时长、实际解码帧数、画面和可解码性，另报分辨率和有理数帧率。
- `python3 -B transcript.py v2probe02 opencode v8d_9b18ac5c02991f5575fd | wc -l` 可在 H4 直接读取指定会话。Codex 原样输出 JSONL，dsh 解压全部事件，OpenCode 以会话行开头，逐条输出原消息和所属的全部 part。原始数据库或回放文件保留不变。

## OpenCode 2.x 原生目标

`opencode` 和 `opencode-v2` 均使用原生目标及镜像 `codemotion:harness-opencode-v2`（`d55faf5b`）。镜像安装官方 [@opencode/cli 2.5.1](https://www.npmjs.com/package/@opencode/cli/v/2.5.1) 和 ripgrep。运行时须保留同目录的 `opencode2.py` 与 `relay.py`，由入口按只读方式挂载。

容器内 `opencode serve` 只监听回环地址，使用本地占位认证。任务入口用 [session.command](https://opencode.ai/docs/build/api) 发送目标，用 [原生目标插件](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/core/src/plugin/goal.ts) 的 RPC 跟踪状态。内置评审会决定继续、完成、等待或暂停。插件原生目标上限 4,000 字符、最多 50 次继续；超长目标保留全文，并将文件路径交给目标插件。失败时保留目标 ID 和会话，重启后使用原生 `goal resume`。隔离环境中关闭文件监听，以免初始化卡在配置目录订阅。按 [v2 配置](https://opencode.ai/docs/compaction) 设定 262,144 输入窗口、32,000 缓冲和输出上限。评审请求也从 provider body 获得相同上限。

- `v2probe01` 首次实测用了独立试验目录下的旧命名 `opencode`。7 次请求均 200，其中 2 次在 SSE 终止后提前关闭。修正中继在 TCP 重置后读取末尾的 HTTP 分块。`v2probe02` 改用正式选择器和压缩，真实目标状态 `complete`，12 次模型请求完全收尾，记录 13 条消息、26 个 part 和 433 条原生事件。
- `v2fault01` 向本地测试服务注入 HTTP 400，观察 `active → paused`。更换容器后同一会话和目标恢复，评审先继续再完成。13 条父消息和 3 条子消息随归档恢复。`v2pressure03` 模拟输入 226,048 和 231,168 token，第三次请求为原生摘要，后续回传摘要标记并通过目标评审。
- `v2-alias-evidence/results.json` 汇总别名切换后的离线检查。`opencode` 启动、`opencode-v2` 续跑时保留了原始会话和目标 ID。环境检查、两条批次、自动压缩及父子任务均使用同一个 v2 物理目录。修正了原生目标去除首尾空白后误判为新目标的问题，并让中继退出前等待最后一个 HTTP 分块。此前失败证据保留在 `v2alias-session` 和 `v2alias-tree`。
- 原生会话表为 `session_v2`、`session_message` 和 `session_part`。额外保留 `.local/state/codemotion/<session>.sse`、同名 JSON 导出，以及 `log/opencode-v2.stream.jsonl` 中的状态变化。子任务 ID 取 `subagent` 工具的 `state.metadata.sessionID`，按 `parent_id` 关联。`verify.py` 直接扫描已有的客户端目录。`transcript.py` 和 `bundle.py` 优先使用已有的同名目录或归档，若未找到 `opencode`，则自动读取 `opencode-v2`。

## 定位子会话

`transcript.py` 默认读取根会话。加 `--sessions` 按父子关系逐层列出 ID、直接父 ID、深度和路径。加 `--session` 只读取指定后代，拒绝其他任务的会话。查询不需要模型或 Docker。

```bash
item=v8d_9b18ac5c02991f5575fd
python3 -B transcript.py children01 codex "$item" --sessions
python3 -B transcript.py children01 codex "$item" --session 01a280a6-7a35-7332-8a47-c2080ec01abc | wc -l
python3 -B verify.py restored-children01
```

| 客户端 | 直接父子关系 | 记录位置 |
|---|---|---|
| Codex | `payload.source.subagent.thread_spawn.parent_thread_id`，另核对 `state_5.sqlite.thread_spawn_edges` | 按 `payload.id` 区分独立 rollout，根与后代的 `payload.session_id` 可能相同 |
| OpenCode 2.5.1 | `session_v2.parent_id`，核对 subagent 工具的 `state.metadata.sessionID` | 同一 SQLite 文件，按各自的 `session_v2.id` 读取 session_message 和 session_part |
| dsh | 子会话头 `parentSession`，核对父会话 `subagent/catalog.childId` | 每条会话独立保存 `session.v4.jsonl.zstd` |

H4 的 `children01` 由 `test_children.py` 用本地固定 SSE 驱动原生工具，每种客户端产生一个根会话和一个子会话。三份归档恢复到 `restored-children01`，六条会话的导出内容逐字节匹配。Codex 分别 33、14 条记录，dsh 分别 47、20 条，OpenCode 分别 3、2 条消息（另有头行）。测试覆盖一层实际子会话和递归查找逻辑，未调用模型。

## 完整归档与恢复

任务全部结束后可用 `bundle.py` 为每种客户端生成独立的 `.tar.zst` 和同名 JSON 报告。只在 H4 操作，不调用模型。原批次保持原样。归档包含客户端目录及对应的顶层启动日志，保留目标、工作区、原生会话、场景依赖、视频、控制流和抓包。原片仍按清单从数据集挂载，镜像内的技能及工具留在对应镜像，归档保留符号链接目标。

```bash
python3 -Bu bundle.py create scene01 archive-scene01 --scaffold codex
python3 -Bu bundle.py restore archive-scene01 restored-scene01 --scaffold codex
python3 -B verify.py restored-scene01 --video
```

创建时将原始格式的抓包副本压入 v8c 数据库，然后对完整副本做 tar 和 zstd 压缩。已有压缩数据库的批次保持原格式。写完后在独立空目录恢复，再对每个常规文件逐字节比较，并核对权限、路径集合、符号链接目标和硬链接关系。通过后才发布归档。还会从恢复目录重新读取原生会话和模型交换索引。恢复时应使用本程序生成的可信归档，目标客户端目录和同名顶层日志不能已存在。

报告中的 `wire_ratio` 是报文 bin 字节数除以报文数据库字节数。`full_ratio` 是整个客户端产物和顶层日志的原始逻辑字节数除以最终归档大小。硬链接的同一份内容只计一次。

## 历史试验与故障记录

早期 `opencode/` 目录包含 1.19.6 记录。当时的通用命令接口和 SDK 没有原生目标，曾使用同会话交付反馈机制。启动、构建和测试这些旧任务的入口均已移除。下列历史结果不代表当前 OpenCode 2.5.1 配置。

2026-12-17 在 H4 以源码 `6411fdd`、`9438791` 及本目录后续修复执行。镜像与日志见 `harnesses/build/`，每条运行实际镜像 ID 见 `trace/<id>/log/run.json`。

- `env01` 三种镜像均用 UID 1001 断网启动，读到同一 1280×720、30000/1001 fps、239 帧的只读原片，WebGL2 的 SwiftShader 可用。非模型请求收到 403。
- `offline02` 对三种客户端分别注入终止型 HTTP 400，再按原会话 ID 续跑。错误和续跑前后的报文均可读。
- `goal01` 的 4,566 字符 Codex 目标在首轮和续跑的原始请求中均完整保留，原生会话 ID 不变。
- `batch01` 三个客户端各处理两条离线任务并读回压缩报文。`batch02` 首个 dsh 进程启动后调度器退出，重启接管后两条任务各执行一次。`batch03` 启动前拒绝重复 ID，另一个单条离线测试中首个工作进程被刻意终止，记录退出码 -9，自动重试成功。`packed01` 从探测副本压缩 24 次交换，用 v8c `check`、`restore` 读取，均无缺口。
- `delivery01` 使用 OpenCode 实际成片复核，239 帧通过。少一帧但时长仍在容差内的副本，以及帧数相同但时长超差 0.397 秒的副本都被拒绝。
- `probe01` 三种客户端各完成 8 次真实模型调用，均识别紫色手套和装有黄色液体的试管。Codex 和 dsh 各有 6 次在 SSE 终止事件之后关闭连接，原始记录保留为传输未完成。首轮 dsh 的 Files 尝试被拒，未单独记录 multipart 文件。后续在中继读取最后的 HTTP 分块，并单独存储 Files 回退报文。
- 初始 Codex 镜像 `33e4018d` 配置和服务端为 262,144。客户端采用未知模型的原生预留 5%，事件中有效窗口为 249,036。自动压缩阈值 230,144 低于该值。
- OpenCode 原镜像 `08b8dc77` 缺少 ripgrep，原生 skill 工具报错后用 read 加载了正文。更新镜像 `5f8f00a3` 加入 ripgrep 15.0.0。`skill01` 使用本地 SSE 测试服务驱动实际 skill 调用和同会话恢复，原生工具已通过。
- `probe02` 在更新后的 OpenCode 镜像上经真实模型调用原生 skill 工具并查看首帧，6 次请求全部 HTTP 200，传输完整。技能探测指定固定标题，省去单独的标题生成请求。正式任务保留原生命名行为。
- `pressure03` 在三种原生 CLI 中用离线 SSE 模拟用量和摘要。Codex、OpenCode 在报告输入 226,048 token 后继续调用工具，报告 231,168 后发起摘要。dsh 的本地估算还需要真实内容，模拟服务逐次发送 80,000 个字符，第 12 个请求为摘要。三者的下次请求均包含唯一的测试摘要标记，测试端随后故意返回 400 结束。该实验只验证原生压缩和接入逻辑，不计入模型实测。

## Codex 262,144 有效窗口

后续新任务在 262,144 / 230,144 / 32,000 组合下使用 `ad0e24dd` 镜像内的 [model_catalog_json](https://developers.openai.com/codex/config-reference)。`codex_catalog.py` 断网读取同版本 CLI 自带目录，保留完整原生条目，根据 [0.178.0 的未知模型默认值](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/models-manager/src/model_info.rs) 和其实际渲染指令增补 DeepSeek 条目。[有效窗口计算](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/protocol/src/openai_models.rs) 的比例设为 100%。服务端及客户端窗口仍为 262,144，自动压缩阈值仍为 230,144。旧会话保留原镜像与配置。

直接使用未渲染的模板会多出不可用的 `update_plan` 说明，`catalog01` 因此被弃用。`catalog07` 和 `catalog09` 在无外网容器内各对比 11 对请求，原生工具定义、开发者指令正文、用户输入和帧图相同。实际执行了读取技能、修改文件、查看源片首帧、读写目标、自动压缩、恢复同一线程和再次完成目标。原始配置事件为 249,036，启用原生目录后为 262,144。`catalog08` 验证新默认配置能自动压缩并带上摘要继续。

原镜像登录 shell 重置 PATH，`scene01` 有一次 `apply_patch: command not found`，后续通过非登录 shell 更新成功。新镜像把同一原生 helper 链接到 `/usr/local/bin/apply_patch`。`catalog09` 使用登录 shell 验证。以上目录对照都使用本地 SSE 响应，不占用实际推理。

正式镜像 `ad0e24dd` 的真实首帧探测 `probe03` 于北京时间 2026-12-17 04:56:31 完成，原生事件确认有效窗口 262,144，目标 `complete`，7 次请求均正常结束。结果识别了 video-scene 路由、239 帧、试管和紫色手套。

### 多次压缩后的目标终止

H4 的 `goal-replay01`、`goal-replay02` 使用原始和新 Codex 镜像，均在本地服务模拟 8 次上下文压缩。第 17 次请求仍有任务全文和目标工具，上一轮临时目标提醒已移出上下文。先返回普通结束消息后，Codex 保持目标 `active` 并启动下一轮，自动补回目标提醒。该轮调用 `goals.update_goal` 后，两条原生线程都进入 `complete` 并以 0 退出。每条共 19 次请求，阶段明细在 `trace/<id>/log/goal-requests.json`。

以上测试验证了原生终止通道。它无法保证模型会主动结束任务。北京时间 2026-12-17 10:31，`scene01`、`scene02` 的真实 Codex 轨迹都在第一轮。各自首包和当时第 805、155 个请求中的任务原文和目标工具一致，尚未调用 `goals.update_goal` 或实际执行最终渲染。程序不会据此强制结束这些任务。

## 不采用长时间暂停转发

在旧镜像上用 `test_relay.py` 的本地响应重现了传输故障。两次实验均等到上一请求的 SSE 终止、HTTP 完整收尾且无在途请求，再暂停隔离容器内的转发进程。Codex 和图片读取工具保持运行。独立进程在控制器退出时恢复转发，后续 41,324,827 字节的请求成功送达。两个原生目标最后都完成，但回读检测到不完整的本地上传，因而不采用这种切换手段。

- `relay01` 暂停 120 秒，留下 3 个只到 80,032 字节的上传。
- `relay02` 暂停 300 秒，留下 6 个只到 80,032 字节的上传，Codex 报告两次重试。

两次测试都没有使用模型服务。失败栈、原始残片和恢复时刻分别保留在实验的 `.log`、`trace/<id>/native/` 和 `handoff/events.jsonl`。没有对 `scene01` 发送暂停信号。

`test_pause.py` 还用同一旧镜像对照了整体容器暂停。它只处理自己的断网测试容器，核实两个已结束的 SSE 请求、下一请求尚未上传、1 秒工具已经启动后才暂停。H4 上 `pause02-120` 由独立进程在控制器退出后恢复，`pause02-300` 由原控制器恢复。两次都保留会话 ID，原生目标均完成，75 次图片查看成功，后续 40,782,879 字节上传完整，4 次请求均返回 200，重试和断流各为 0。

然而活跃子工具的 3 秒截止时间仍然推进。未暂停时它在约 1.016 秒完成，暂停后分别耗时 120.655、300.685 秒，都触发超时。故整体暂停也未用于实际任务。详细结果分别见 `pause02-120.log`、`pause02-300.log` 及两个实例的 `trace/<id>/log/pause.jsonl`。

## 同一原片的完整白模

`scene01` 选 `v8d_9b18ac5c02991f5575fd`。三条任务同用源片和 v8c 工具。模型窗口、输出和压缩阈值分别为 262,144、32,000、230,144。原片完整时长 7.974633 秒，1280×720，共 239 帧，帧率 30000/1001。本批在严格发布检查上线前启动，容器的初始时长容差 1 秒。使用 `python3 -B verify.py scene01 --video` 按新标准核对。

- Codex 原镜像 `33e4018d` 于北京时间 2026-12-17 14:51:06 自然交付，耗时 14 小时 34 分 54.85 秒。原生会话 `01a27fa3-d056-7b82-94f5-59f18c6de6a0` 完成 12 次上下文压缩。第一轮结束时目标仍为 active，原生续轮后调用了 update_goal，最终为 complete。1,175 个交换全部 HTTP 200、正常收尾，原生轨迹 9,649 行，App Server 938,360 个事件。成片按严格规则复检，时长、画幅、帧率和解码帧数均匹配原片。
- OpenCode 于北京时间 2026-12-17 01:18:21 交付，原镜像 `08b8dc77` 用 read 读取技能。两次预检通过，最终报告 7 个可见实体。帧数、帧率、分辨率和时长都与原片一致。74 次调用全部 HTTP 200，传输均正常结束。SQLite 保留 74 条消息、308 个 part，另有 307 条 CLI 事件。
- dsh 于北京时间 2026-12-17 01:58:33 交付，原生 `/goal` 状态为 `completed`，预检报告共 8 个实体、7 个可见。第 125 次请求生成上下文摘要，后续输入降至 60,161 token。严格复检的帧数、帧率、分辨率和时长均匹配。146 次模型请求全部 HTTP 200，另有 421 次本地 Files 回退。原生会话 1,037 条记录，CLI 事件 1,042 条，模型响应均正常结束。
- 以 dsh 本条已完成会话的抓包副本验证 `8c3a58a` 及后续压缩修正，工作区和原始报文保留在 `scene01`。模型与 Files 正文合计 854,774,351 字节，数据库 33,222,656 字节，未发现缺口。统计不含工作区、视频和日志。明细见 `packedscene01/dsh/deepseek-v4.1-flash/report.json`。

## 第 245 行的完整白模

第二组对照固定使用 `v8d/h4/items.jsonl` 第 245 行，ID 为 `v8d_5df07784548d40a638e7`。原片为 1006×720、143 帧、25 fps、5.72 秒。运行时开启 `--storage compact`。下列成片均已用解码帧数和 0.25 秒时长容差独立复核，分辨率、帧数、帧率和时长与原片一致。

| 目录 | 模型请求 | 原生轨迹 | 报文压缩比 | 完整归档大小 |
|---|---:|---|---:|---:|
| `v2scene02/opencode-v2` | 106 | 106 条消息、237 个 part、11,702 条服务事件 | 42.16 倍 | 49,172,536 字节 |
| `scene02/dsh` | 116 | 860 条记录、865 条事件 | 30.92 倍 | 212,763,359 字节 |
| `scene02/opencode`（历史 1.x） | 77 | 77 条消息、306 个 part | 24.98 倍 | 156,948,476 字节 |

OpenCode 2.5.1 的内置目标 ID 为 `b2ff30f1-3812-4fc2-aa18-8b5cffd40b2d`，状态 `complete`。第一步 read 读取了 `media2threejs/SKILL.md`。dsh 的原生目标状态为 `completed`，另有 326 个本地 Files 请求。三份已完成工作区的报文无缺口，已独立恢复并逐文件比对。核验报告在 `archive-v2scene02/opencode-v2.json` 与 `archive-scene02/{dsh,opencode}.json`。

## Codex 网关中断和心跳

在 H4 通过旧镜像 `33e4018d` 及本地 HTTP 服务核对 Responses 客户端行为。`test_gateway.py` 对齐网关 `with_heartbeats` 的 15 秒注释心跳及 `server_error` 的序号、消息和结束方式。故障响应在 error 处结束，不追加成功事件。每条使用不同 UUID，在该条的所有请求中保持同一线程。下列结果都是离线测试，未触发在线切换。

| H4 目录后缀 | 首次流 | 重试 | 结果 |
|---|---|---:|---|
| `text-120` | 正文增量后出错 | 1 | 重发 JSON 相同，临时正文只保留在 SSE 和 CLI 增量事件，未进正式 rollout |
| `argument-120` | 工具参数未闭合时出错 | 1 | 重发 JSON 相同，参数残片只保留在线包，未执行该残片 |
| `committed-120` | 工具完整提交后出错 | 1 | 续请求增加同一 call ID 的工具调用和结果，实际文件只写一次 |
| `wait-120` | 仅 8 次心跳后继续 | 0 | 首请求约 120 秒，完成 |
| `wait-300` | 仅 20 次心跳后继续 | 0 | 首请求约 300 秒，完成 |

前三条在第二个请求等待 120 秒，均无传输截断。前两条重发的原始字节中仅 `client_metadata` 键顺序改变。五例最终目标均为 `complete`，各执行一次可见的文件写入。第三条模拟服务在收到已提交工具结果后不再发相同动作，不能由此保证任意模型都不会重复调用。HTTP 200 只表示传输状态，还需检查 SSE 中的失败与成功事件。

H4 实际切换的单独记录见 `harnesses/client-switch-466.json`。北京时间 2026-12-17 06:28:27.127，`scene01` 中 Codex 第 466 个请求正常收尾。第 467 个请求在 06:28:29.198 开始，发送给网关的正文 42,648,202 字节，首个模型事件前收到 8 个心跳，06:30:45.932 以 `response.completed` 结束。第 468 个及后续请求沿用同一线程。06:37:51 留存快照时，前 478 个已结束交换全部为 200，无传输中断和原生重试通知。

第二次切换记录见 `harnesses/client-switch-534.json`。北京时间 07:24:04.315 第 534 个请求收尾，第 535 个于 07:24:05.607 开始，正文 23,065,726 字节，首事件前收到 8 个心跳，07:26:38.323 正常结束，第 536 个也成功。可用 `python3 -B switch_report.py --run scene01 --item v8d_9b18ac5c02991f5575fd --boundary 534` 在原始或已压缩轨迹中重查，输出时间使用 UTC。

北京时间 14:42:29.301 的双会话切换发生在 `scene01` 第 1,159 个请求与 `scene02` 第 434 个请求完整收尾之后。下一次请求分别在 14:42:30.283 和 14:42:30.255 开始，均在 7 个心跳后正常收到 `response.completed`，后续请求继续沿用各自的原生会话。详见 `client-switch-scene01-1159.json`、`client-switch-scene02-434.json`。

在 `harnesses/gateway01-<后缀>/codex/deepseek-v4.1-flash/trace/<id>/log/gateway-result.json` 读取 UUID、各请求心跳、重试字段、增量去向和实际命令次数。以下命令只回读已有结果。

```bash
for spec in text-120 argument-120 committed-120 wait-120 wait-300; do
    python3 -B test_gateway.py --check-only --run "gateway01-$spec" --case "${spec%-*}" --hold "${spec#*-}"
done
```
