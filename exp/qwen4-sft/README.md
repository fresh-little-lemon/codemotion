# H5 上的 Qwen4-35B-A3B 全参 SFT

在项目目录的 `exp/qwen4-sft` 下操作。使用镜像 `lwm-swift:qwen4-validated-deps-261208`，H5 镜像 ID 前缀为 `29619209b00c`。私有模板和框架补丁由管理员放在 `.private/infra/`，文件名及容器挂载位置见 [env.sh](env.sh) 和 [launch.sh](launch.sh)。Git 中不包含这些文件、数据、缓存、日志或模型。

## 准备训练数据

默认读取项目下 `data/deepseek-v41-flash-1214/v8b/ms-swift-sft/training/{train,held}.jsonl`。上游按源视频隔离两组数据。每行包含 `messages`、序列化为 JSON 字符串的 `tools` 及按 `<image>` 顺序排列的绝对路径 `images`。助手消息带布尔值 `loss`。有思考时将正文写在 `content` 开头的 `<think>…</think>` 内。工具参数用 JSON 字符串，工具回执和图片顺序与调用顺序一致。

```bash
export Q4_TAG=v8b-tools
export Q4_WORKERS=16
bash prep.sh audit train held
bash prep.sh fit
bash launch.sh probe --dry-run
bash launch.sh full --dry-run
```

- `Q4_DATA` 可覆盖数据目录。准备阶段仅开放驱动库，GPU 不可见。每个阶段的日志和退出码保存在 `runs/$Q4_TAG/`。
- `audit` 逐行按训练模板完整展开图片、工具和历史回复，检查全部标签位置、思考正文、工具控制符和图片网格。报告为 `{train,held}.audit.jsonl` 和 `{train,held}.summary.json`。行号 `row` 从 0 起，结果按进程完成顺序写入。`length` 是完整 token 数。`offsets` 为模板附加系统提示之后各消息的起点和最后的结束位置。
- `fit` 会对含 `training/*.index` 的轨迹批次执行[缓存一致性检查](check_cache.py)。Swift 将每个工具调用展开为独立的 `tool_call`，把参数转换为对象，通过工具名称和原顺序关联回执。检查覆盖所有训练和留出行，逐一比对实际 Arrow 中的顺序、文本、工具、监督开关、图片路径和长度。
- `status=overlength` 表示超过 262144。需要上游按消息边界拆分，确保每个原目标恰好监督一次。存在超长或错误时退出码为 1。更换标签后可用 `Q4_TAG=v8b-tools bash prep.sh audit train held --reuse-tag v8b` 复用逐字节相同且已通过的行。仅在模型、模板和图片都未变时复用。后续命令应使用新标签。
- 小样检查可选 `Q4_TAG=sample bash prep.sh audit train held --limit 8`。正式 `fit` 要求两组全量通过。它把 Swift 处理后的行和真实长度写入 Arrow 缓存，训练加载时按需编码。每 1000 行按 Swift 原生算法拼包。为补齐全局批次，最多另拆 4 个多会话包，只在会话间切分。核对每行恰好出现一次、真实加载器索引、代表性拼包的标签和位置归零，结果在 `fit.json` 及 `{full,probe}/{train,held}.bins`。
- [q4_runtime.py](q4_runtime.py) 为纯文本行补齐 Qwen4 位置编码要求的模态标记，并让训练和准备阶段使用相同的拼包调整。保留最近两个导出时按步数排序，历史最优指标可能对应已经轮换掉的导出。
- 图像较多时，可以用 `bash prep.sh fit --probe-visual` 把正式训练中视觉 token 最多的一包加入压测。样本会去重并按原生算法重新装包，实际步数及视觉峰值分别见 `fit.json` 的 `probe.train.steps`、`probe.train.max_visual_tokens`，可与 `full.train.max_visual_tokens` 对照。

## 启动与观察

`bash launch.sh probe` 和 `bash launch.sh full` 都启动独立的后台容器，需单机分配全部 8 张 H800。两步压力测试使用最长单条及高负载拼包，结果写入 `runs/$Q4_TAG/probe/output/`。正式训练独立从底模启动，写入 `output/v8b/vX-时间戳/`。可用 `Q4_PORT` 覆盖默认端口 29877，用 `Q4_OUTPUT` 覆盖正式输出根目录。

本轮采用 BF16，语言模型训练范围沿用交接配置，冻结视觉塔、对齐层和常驻 CPU 的 n-gram 表，关闭 MTP。TP8、EP8、SP，微批 1，全局累积 5 包，完整训练 1 轮。峰值学习率 3e-5，5% 预热，余弦降至 1e-7。每步写 Swift 的 `logging.jsonl`。

默认每 240 步及最后一步评估并导出 safetensors，保留最近两份。可分别设置 `Q4_EVAL_STEPS` 和 `Q4_SAVE_STEPS`。训练采用同步保存。此镜像的导出路径在仅保留 safetensors 时关闭异步保存。单次导出耗时约 2 分钟，远低于 38 个完整验证步的总耗时。未保存优化器状态，导出权重可用于推理或作为新训练起点。

```bash
stage=full
cid=$(cat "runs/$Q4_TAG/$stage/latest.cid")
docker logs --tail 40 "$cid"
docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$cid"
```

容器命令、ID、日志和退出码按启动时间写入 `runs/$Q4_TAG/$stage/`。容器返回 ID 表示已提交。训练启动后应看到两组 `packing checked` 和真实训练步数。

## 本轮正式任务

当前 H5 任务 `v8b-tools` 于北京时间 2026-12-17 10:14:39 从底模启动，容器为 `codemotion-q4-v8b-tools-full-20261217T021439Z`。权重及 Swift 日志在 `output/v8b/v1-20261217-101506`。9,692 条训练行拼为 8,435 包，训练 1,687 步。230 条留出行拼为 190 包，每次验证 38 步。

此前的 v0 在 80 步后停用。它屏蔽了工具返回错误的助手回复，也连带屏蔽了同轮成功的并行调用。修复程序 [restore_tool_supervision.py](restore_tool_supervision.py) 根据原始目标和调用 ID 恢复训练集 18,722 轮、留出集 436 轮，重叠历史只计一次。训练监督 token 增加 42,302,073。常规[轨迹导出](../../src/codemotion/trajectory/README.md)已直接保留这些调用，新批次无需执行修复脚本。

`memory.py` 让长短微批复用相同规格的锁页缓冲区，按实际张量长度复制。每个进程只为训练加载器开启一个工作进程，验证时直接读取。计时与内存记录在 `runs/v8b-tools` 下。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/qwen4-sft
python3 -B status.py v1-20261217-101506 --tag v8b-tools
docker logs --tail 30 "$(cat runs/v8b-tools/full/latest.cid)"
```

`status.py` 读取容器状态、原生日志、检查点索引和磁盘剩余量。Swift 可能重复写同一步，`step` 取最大的迭代编号，`optimizer.updated` 和 `skipped` 则分别取自 Megatron 日志。先看是否真正更新，再看 loss 和梯度。`index_matches` 检查导出索引和分片清单。导出尚未写完时该值可能为 false。单份模型按压测结果估算约 104 GiB，轮换期间要为三份模型暂留约 313 GiB。当前配置仅保留最近两份，权重未包含优化器状态，无法无损续接中断的优化器进度。

### 本地巡检断开时的记录

H5 正在运行 `python3 -B status.py v1-20261217-101506 --follow`，写入 `runs/v8b-tools/v1-20261217-101506.progress.jsonl`。启动时固定训练容器 ID，看到步数、验证、导出分片、上传状态或异常变化才追加，训练退出后自动结束。脚本只看训练状态，不读取密钥，不向训练进程发送信号。记录文件有独占锁，查看时直接用 `tail`。

### SwanLab

[本轮私有实验](https://swanlab.cn/@3d-code-gen-cogevol/codemotion/runs/0vsnol62) 由独立的 `cm-metrics-v1-20261217-101506` 上传。训练容器不接触 SwanLab 凭据。上传器以只读方式挂载 `~/.config/codemotion/swanlab.token`，只上报允许的配置、统计和指标，关掉终端转发与环境探测。SwanLab 端的汇总值可与 `logging.jsonl` 相互核对。

新任务在产生 `args.json` 后执行 `Q4_TAG=<任务标签> bash metrics.sh <Swift版本目录名>` 一次。状态保存在 `runs/<任务标签>/swanlab-<版本>/`。上传容器退出后，检查 `docker logs --tail 30 cm-metrics-<版本>`，再用 `docker start cm-metrics-<版本>` 按持久化实验 ID 恢复。`sent.json` 只记录本地交给 SDK 的进度，远端到账情况以项目页面为准。训练容器遭系统强制终止时可能来不及写退出码，此时用 `status.py` 核实训练状态。

## 压力测试与数据核查

正式训练之前，用 4 条真实训练样本组成 3 个压力测试包并执行 3 次参数更新，另用 1 个留出包验证。压测的验证损失为 0.75459933，25 个模型分片完整导出，退出码为 0。仅清除压测权重，保留 `runs/diag-visual-plan/probe/` 日志。正式版本从原始基座独立启动，学习率从预热起点逐步升至 3e-5。

2026-12-17 的真实数据 CPU 诊断覆盖了长度 262124 的单条、含 111993 个视觉 token 的单条及 262106 的双会话包。三包经过缓存加载和逐 token 标签、位置边界检查，见 H5 `runs/diag-visual-plan/diag.log`。另有 3 行共 5 张极窄图片触发长宽比限制。独立副本保留原图像素，将短边居中补白到 32 像素，均通过检查，见 `runs/diag-ratio/diag.log`。正式输入和图片由数据准备流程单独处理。

2026-12-17 在 H5 仅用 CPU 合成样本验证了图文与纯文本混合、空思考、屏蔽回复、工具调用、增量复查和 268320 token 超长报告。合成训练与留出集分别为 17、9 行，拼包由 4、1 调整为各 5 包。两步测试集的单条为 201320 token，三条拼包为 221560 token。已用镜像内参数解析器核对全部启动参数和保留顺序。初始纯文本位置编码报错及修复复测在 H5 的 `.private/load/fit.log`、`.private/load/fit2.log`，参数和增量测试在同目录 `parser.log`、`reuse2.log`。这些检查不覆盖正式数据、GPU 前后向或导出。
