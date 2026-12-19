# CodeMotion v8i 复刻实验

在 H4 的 CodeMotion 独立实验目录验证。保留原生 Claude Code、既有 v8c-fps 镜像及原始运行目录。所有备选 skill、场景模块和提示词按实验装入只读目录。无需修改公共 v7z 或其他仓库。

## 审片入口

在 H4 或通过共享盘打开 `/data/data1/lwm_workspace/gsy/codemotion/data/deepseek-v41-flash-1214/v8i/h4/delivery/review.html`。单文件包含 21 条视频，约 30 MiB，无需外网。选择器支持按案例切换、慢放、逐帧前后、跳到缺陷时间和比较不同档位。渲染结果、参考输入和训练轨迹都留在服务器。页面最多包含用于审片的压缩预览和数值摘要。

| 服务器相对路径 | 用途 |
| --- | --- |
| delivery/web/comparisons/*.mp4 | 左边原片，中间旧版，右边新版，按相同帧号对齐。仅预览按比例缩放 |
| delivery/all.jsonl | 每个已完成版本一行，含文件路径、规格检查、画面指标、几何证据、成本和初筛 |
| delivery/summary.json | 展示版本、各组整体汇总和数据更新时间 |
| metrics/实验名/任务名/ | cost.json、visual.json、screen.json 和易错帧对照图 |
| 实验名/bundle/ | 该次具体使用的任务说明、skill、工具和输入提示。复盘时以此为准 |
| 实验名/claude_code/deepseek-v4.1-flash/ | whitebox、workspace、trace、wire-store、任务清单 |
| interim/ | 尚在运行的旧版独立快照，未计入完成率或正式旧版成本 |

可在本机用 `ssh -L 17836:127.0.0.1:17836 h4` 连接，然后访问 [本机审片页](http://127.0.0.1:17836/)。远端的 `serve.py` 仅绑定 H4 的 127.0.0.1，仅允许访问审片页面、汇总和预览 MP4。若服务未启动，可直接打开上述单文件，或在 H4 实验目录执行 `python3 serve.py`。

## 应该选哪个档位

默认用 **low** 直接描述场景。普通器材、单手动作和静态支撑优先使用它。遇到多人遮挡、重要实验变化遗漏或几何检测报警时，再比较 high 的结果。当前实现按指定档位独立运行，未默认对所有失败自动再抽一次。实现中不限制上下文、输出、可用工具或迭代次数。不要仅根据是否输出 MP4 判断效果。

| 比较组 | 条数 | 每条新增 token | 请求 | 工具调用 | 初筛候选 | 每条候选新增 token | 画面排序均值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| studio4 关闭思考 | 3 | 34,080 | 14.3 | 15.3 | 0 | — | 0.3665 |
| studio4 low | 3 | 206,450 | 24.0 | 32.3 | 2 | 309,676 | 0.5134 |
| studio4 high | 3 | 275,209 | 42.3 | 55.0 | 2 | 412,813 | 0.5042 |
| holdout4 low | 10 | 228,759 | 30.1 | 37.5 | 2 | 1,143,793 | 0.4778 |
| holdout4 high | 10 | 565,765 | 45.5 | 58.7 | 0 | — | 0.5190 |
| blind5 low | 6 | 254,740 | 27.2 | 31.2 | 4 | 382,111 | 0.4975 |
| blind5 high | 6 | 405,417 | 41.8 | 46.2 | 4 | 608,126 | 0.5081 |

初筛候选是进一步人工验看的短名单。未签收为训练级合格，也未写入训练集。分母为同档实际通过初筛的数量，分子包含这一组所有已完成任务的开销。0 条候选时不能估算单位合格成本。holdout4 的 high 提升了画面均值，同时有多例接触、穿插或规格问题，不能单看视觉分数。三组均全部交付。holdout4 与 blind5 分别来自不同阶段，后者在修正前一轮暴露的模板缺陷后新增，按源视频隔离，不能合为一个固定版本指标。

六档同片对照使用 studio3，每档三条。实测新增 token 均值依次为 off 154,666、low 185,188、high 495,589、xhigh 337,487、max 1,165,292、ultracode 1,160,399。分别得到 0.3560、0.4817、0.5082、0.4446、0.5269、0.5458 的排序均值。off 出现过一条 278 次请求的异常返工。Claude Code 的 ultracode 在本镜像里发送 xhigh，H4 两个网关的本地编码器把 low 映射成 50，medium/high/xhigh 映射成 75，max 映射成 100。实际输出还与 Claude Code 的工作流有关。同一后端值的画面差异不能归因于推理强度。关闭思考使用显式 thinking.disabled，不能只依赖省略字段。参考 [Claude Code 模型配置](https://code.claude.com/docs/en/model-config) 与 [DeepSeek Messages 兼容接口](https://api-docs.deepseek.com/guides/anthropic_api/)。

新增 token 取 Messages 中未命中输入、缓存写入和输出之和，含缓存总量另加 cache_read_input_tokens。工具调用来自服务端返回的 tool_use。写入是 Write/Edit 等和可能落盘的 Bash 命令估计，含部分辅助文件。少量重试或错误响应没有 usage。cost_status=lower_bound 时成本只代表已返回的下界。留出集 low 有 1 条、high 有 5 条，追加集 low 有 1 条、high 有 2 条存在这种情况。三条 studio4 数据完整。不要把缓存读取和真实生成开销等价。

### 三条截图样例

旧版前两条来自 v8h，第三条来自 v8h-pre-rsi。均按实际截图匹配且已检查原片。新版本都在同一 H4 服务上运行。旧样例涉及引擎切换，不用于引擎性能归因。

| 原片与问题 | 预览版本 | 新增 token 旧→新 | 请求旧→新 | 工具旧→新 | 审片结论 |
| --- | --- | ---: | ---: | ---: | --- |
| 双手玻璃试管 dc7cc224 | studio4 low | 717,720 → 142,075 | 333 → 20 | 375 → 28 | 两管从斜向接近到竖起，手背方向与持物关系改善。指节仍硬，末段合拢不够准 |
| 蓝底旋塞 54897a79 | studio4 high | 1,258,812 → 131,212 | 279 → 34 | 359 → 35 | 修正了反腕和巨手遮挡，支架及软管可辨认。旋塞细节、手指接触和入画时刻有偏差 |
| 紫色手套过滤 e31ea2d6 | studio4 high | 838,864 → 230,642 | 278 → 23 | 372 → 31 | 人体、手套和台面关系更完整。杯底仍粗糙，锥形瓶曾被画成过滤器，4.1–5.9 秒附近有交叠警报，需复核 |

上表是看过画面后选择的展示片段。按事先统一的 low 比较同三条，新增 token 总量从 2,815,396 到 619,351，含缓存总量从 108,944,548 到 3,433,303，模型请求从 890 到 72，工具调用从 1,106 到 97，估算写入从 341 到 17。三条排序均值从 0.4496 到 0.5134。以固定 low 比较另六条追加片段，新增 token 从 5,574,295 到 1,528,442，请求从 2,181 到 163，工具从 2,528 到 187。六条中四条评分提升，分液和双手瓶组回退。

## 技术选择与依据

1. 原先逐 0.2 秒写动作表、逐 0.25 秒检查再改动。真实轨迹里同类脚本反复写，旧版有任务误传放大倍率 1,000，两个工具进程一度占约 489 GiB。只终止该任务的两个异常工具进程，原会话和证据保留。新代理容器单任务 24 GiB 内存保护。原视频和渲染规格未因此缩小。
2. 新版首次请求直接附带九格带时间的原片和接口说明。原片仍挂载可按需查看。模型以一个 shot.json 表达对象、关系和关键姿态，可直接使用可编辑 TypeScript 完成需要自定义的机制。先预览，聚焦可见错误，最终交给原生 whitebox-render。前面两个实验保留了原版 /goal。studio3 起首轮使用 Claude Code 原生 stream-json 多模态入口和退出检查，重试仍沿用会话恢复。没有修改 Claude Code。
3. [MediaPipe](https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker/python) 手部与 [RTMW / RTMLib](https://github.com/Tau-J/rtmlib) 全身结果作为可选定位提示。双管片第一套只稳定识别到一只手。多人片 294 帧中第一套只有 5 帧检出手，第二套每帧都检测到至少两个人，但有观众和遮挡误检。只把必要提示送进上下文。人体由同一肩、肘、腕链驱动，固定骨长，优先保持投影位置，对不可达目标记错位，抓握与器材共用局部轴。手使用现有 WebXR 蒙皮手网格。头部从 [MakeHuman HM08 的 CC0 网格](https://github.com/makehumancommunity/makehuman/blob/master/makehuman/data/3dobjs/base.obj) 仅提取头部，服装、腿、骨架用程序生成。参考 [ContactOpt](https://arxiv.org/abs/2104.07267) 对接触和穿透分开处理，未声称使用其训练模型。
4. [GVHMR](https://github.com/zju3dv/GVHMR)、[WHAM](https://github.com/yohanshin/WHAM)、[HaMeR](https://github.com/geopavlakos/hamer)、[SAM 3D Body](https://github.com/facebookresearch/sam-3d-body) 是重要的下一轮全身和手部候选。这轮没有用它们替换基线。全身转动仍遇到躯干遮挡和脚底漂移。保留 Three.js 进行实测，当前瓶颈主要是模型给错深度、坐标和接触关系。没有进行 Blender 同片对照，不能宣称后端优劣。
5. 器材工具提供带口沿、颈部、液面、刻度、夹具、旋塞和接管的几何组件。区分滴液和连续流，支持给定重力下的抛物线及摆动轨迹。它们是几何和运动约束，没有完整流体、刚体或皮肤模拟。真实玻璃折射、遮挡和复杂手指接触仍会失败。

## 评估与筛选

参考 [VBench](https://vchitect.github.io/VBench-project/assets/vbench/VBench_paper.pdf) 的分项思路，采用与原片成对的指标。对所有帧检查可解码性、帧数、宽高、帧率、时长和 PTS。用全片亮度变化分布衡量运动区域和时间，用 16 个同步位置的 DINOv2-L 全局和局部特征衡量视觉对应，轮廓双向匹配加边缘密度比衡量结构和简化程度。正常静止原片不因变化量低扣分。外部评估离线运行在 CPU 上，原视频参考特征组内复用，无额外模型请求。

画面排序值由语义、轮廓、运动加权得到，普通片权重为 45%、30%、25%，低动态片为 60%、40%、0%。阈值仅用于分流。手、关节、抓握、物体跳动和碰撞体近似值单独保存，严重事件阻止自动推荐。强制核查的范围见 screen.py。DINO 和轮廓评分不能判断液滴或动作意图，接触体交叠也不能单独证明穿模。每一条均标明需要人工确认。原版缺少同级的几何输出，不能拿候选率直接比较新旧优劣。

输出规格已经在新版显式指定。核对时发现旧版瓶组只有 300×150，旧版杠杆为 960×540。新版 1920×1080 杠杆与牛顿摆出现平均帧率分数微差，最大时间戳误差分别为 0.0416 与 0.6666 毫秒，均单独标记。源视频没有改动。旧版未结束的五条提供单独标明的中间场景，不冒充终态。

## 复现与回退

在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/v8i` 执行。使用现有只读 `codemotion:v8c-fps`（b21319a21a9b）、Claude Code 2.1.310、DeepInfer 1214 引擎 1278a0b82734、网关 5d643182f262。上下文 262,144，最大输出 32,000，自动压缩窗口 230,144。沿用原有 capture 与 wire-store。特征模型和动作模型在 public/models，下文仅使用服务器既有的 CPU 环境。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/v8i
../../env/v8i/py/bin/python prepare.py tubes valve filter
python3 run.py review_low --cases tubes valve filter --modes low --check
python3 run.py review_low --cases tubes valve filter --modes low
python3 evaluate.py review_low
```

每次用新实验名，启动器自动派生离线评价进程，已有输出可用最后一条命令补算。只有需要对照原版时才指定 `--legacy --modes off`。执行 `python3 gallery.py`、`python3 publish.py`、`python3 offline.py` 可刷新本轮固定审片集。旧版回退沿用 `exp/v8h`，无需重建共享镜像。不同版本的记录和捕获保留在各自目录，旧实验不在原地改写。
