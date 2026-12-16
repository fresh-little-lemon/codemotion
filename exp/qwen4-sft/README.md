# H5 上的 Qwen4-35B-A3B 全参 SFT

在项目目录的 `exp/qwen4-sft` 下操作。使用镜像 `lwm-swift:qwen4-validated-deps-261208`，H5 镜像 ID 前缀为 `29619209b00c`。私有模板和框架补丁由管理员放在 `.private/infra/`，文件名及容器挂载位置见 [env.sh](env.sh) 和 [launch.sh](launch.sh)。Git 中不包含这些文件、数据、缓存、日志或模型。

## 准备训练数据

默认读取项目下 `data/deepseek-v41-flash-1214/v8b/ms-swift-sft/training/{train,held}.jsonl`。上游按源视频隔离两组数据。每行包含 `messages`、序列化为 JSON 字符串的 `tools` 及按 `<image>` 顺序排列的绝对路径 `images`。助手消息带布尔值 `loss`。有思考时将正文写在 `content` 开头的 `<think>…</think>` 内。工具参数用 JSON 字符串，工具回执和图片顺序与调用顺序一致。

```bash
export Q4_TAG=v8b
export Q4_WORKERS=16
bash prep.sh audit train held
bash prep.sh fit
bash launch.sh probe --dry-run
bash launch.sh full --dry-run
```

- `Q4_DATA` 可覆盖数据目录。准备阶段仅开放驱动库，GPU 不可见。每个阶段的日志和退出码保存在 `runs/$Q4_TAG/`。
- `audit` 逐行按训练模板完整展开图片、工具和历史回复，检查全部标签位置、思考正文、工具控制符和图片网格。报告为 `{train,held}.audit.jsonl` 和 `{train,held}.summary.json`。行号 `row` 从 0 起，结果按进程完成顺序写入。`length` 是完整 token 数。`offsets` 为模板附加系统提示之后各消息的起点和最后的结束位置。
- `status=overlength` 表示超过 262144。需要上游按消息边界拆分，确保每个原目标恰好监督一次。存在超长或错误时退出码为 1。更换标签后可用 `Q4_TAG=v8b-final bash prep.sh audit train held --reuse-tag v8b` 复用逐字节相同且已通过的行。仅在模型、模板和图片都未变时复用。后续命令应使用新标签。
- 小样检查可选 `Q4_TAG=sample bash prep.sh audit train held --limit 8`。正式 `fit` 要求两组全量通过。它把 Swift 处理后的行和真实长度写入 Arrow 缓存，训练加载时按需编码。每 1000 行按 Swift 原生算法拼包。为补齐全局批次，最多另拆 4 个多会话包，只在会话间切分。核对每行恰好出现一次、真实加载器索引、代表性拼包的标签和位置归零，结果在 `fit.json` 及 `{full,probe}/{train,held}.bins`。
- [q4_runtime.py](q4_runtime.py) 为纯文本行补齐 Qwen4 位置编码要求的模态标记，并让训练和准备阶段使用相同的拼包调整。保留最近两个导出时按步数排序，历史最优指标可能对应已经轮换掉的导出。
- 图像较多时，可以用 `bash prep.sh fit --probe-visual` 把正式训练中视觉 token 最多的一包加入压测。样本会去重并按原生算法重新装包，实际步数及视觉峰值分别见 `fit.json` 的 `probe.train.steps`、`probe.train.max_visual_tokens`，可与 `full.train.max_visual_tokens` 对照。

## 启动与观察

`bash launch.sh probe` 和 `bash launch.sh full` 都启动独立的后台容器，需单机分配全部 8 张 H800。两步压力测试使用最长单条及高负载拼包，结果写入 `runs/$Q4_TAG/probe/output/`。正式训练独立从底模启动，写入 `output/v8b/vX-时间戳/`。可用 `Q4_PORT` 覆盖默认端口 29877，用 `Q4_OUTPUT` 覆盖正式输出根目录。

正式任务为 BF16 语言模型全参，冻结视觉塔和对齐层，关闭 MTP。TP8、EP8、SP，微批 1，累积 5 包，完整训练 1 轮。峰值学习率 3e-5，5% 预热，余弦降至 1e-7。每 80 步及最后一步评估并导出 safetensors，保留最近两份。未保存优化器状态，导出权重适用于推理或新训练起点。每步写 Swift 的 `logging.jsonl`。

```bash
stage=full
cid=$(cat "runs/$Q4_TAG/$stage/latest.cid")
docker logs --tail 40 "$cid"
docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$cid"
```

容器命令、ID、日志和退出码按启动时间写入 `runs/$Q4_TAG/$stage/`。容器返回 ID 表示已提交。训练启动后应看到两组 `packing checked` 和真实训练步数。

## 已做验证

2026-12-17 的真实数据 CPU 诊断覆盖了长度 262124 的单条、含 111993 个视觉 token 的单条及 262106 的双会话包。三包经过缓存加载和逐 token 标签、位置边界检查，见 H5 `runs/diag-visual-plan/diag.log`。另有 3 行共 5 张极窄图片触发长宽比限制。独立副本保留原图像素，将短边居中补白到 32 像素，均通过检查，见 `runs/diag-ratio/diag.log`。正式输入和图片由数据准备流程单独处理。

2026-12-17 在 H5 仅用 CPU 合成样本验证了图文与纯文本混合、空思考、屏蔽回复、工具调用、增量复查和 268320 token 超长报告。合成训练与留出集分别为 17、9 行，拼包由 4、1 调整为各 5 包。两步测试集的单条为 201320 token，三条拼包为 221560 token。已用镜像内参数解析器核对全部启动参数和保留顺序。初始纯文本位置编码报错及修复复测在 H5 的 `.private/load/fit.log`、`.private/load/fit2.log`，参数和增量测试在同目录 `parser.log`、`reuse2.log`。这些检查不覆盖正式数据、GPU 前后向或导出。
