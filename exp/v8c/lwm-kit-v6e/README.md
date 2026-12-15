# lwm-kit：白模统一人手 + 场景接口（容器内 /opt/lwm-kit，旧名 /opt/lab-hand）

每个白模里的人手都用这一个部件，H3 学到的就是一个固定对应关系：“这只手 → 真人手”。
不要用球体、圆柱自己搭手，也不要画机器人、机械臂或躯干。

- 网格：WebXR generic-hand（MIT，Copyright (c) 2019 Amazon，见 `assets/LICENSE-generic-hand.md`），每只手 25 个关节，带蒙皮。
- 代码：`src/labHand.ts` + `src/handData.ts`（由 `tools/glb2ts.py` 从 glb 生成，内嵌 base64，不需要加载器或资源 URL）。
- 依赖：只用 `three`（0.180，与 media2threejs 模板一致）。
- 样图：`out/gloves.png`（手套和袖子颜色）、`out/grips.png`（握法）、`out/hold.png`（握烧杯 + 捏玻璃棒）。

## 给 agent 的用法（容器里在 `/opt/lwm-kit/`）

```ts
// 1. 四个文件原样拷进场景工程：mkdir -p scene/src/kit && cp /opt/lwm-kit/src/*.ts scene/src/kit/
import { createLabHand } from './kit/labHand';
import { registerEntity, installLwmState } from './kit/lwmKit';

const right = createLabHand({ side: 'right', glove: 'purple', sleeve: 'labcoat' });
scene.add(right.root);

// 2. 按原片逐段写关键帧；每帧调用 anim(t)
const anim = right.track([
  { t: 0.0, at: [0.30, 0.15, 0.10], fingers: [-1, 0, 0], palm: [0, -1, 0], grip: 'relaxed', visible: false },
  { t: 0.8, at: [0.12, 0.08, 0.02], fingers: [-1, -0.2, 0], palm: [0, 0, -1], grip: 'open' },
  { t: 1.4, at: [0.00, 0.05, 0.00], anchor: 'grip', fingers: [0, 0, -1], palm: [-1, 0, 0], grip: 'cylinder', radius: 0.035 },
]);
```

| 参数 | 含义 |
|---|---|
| `side` | `'left'` / `'right'`（按原片里是哪只手，不按画面左右） |
| `glove` | `none`（裸手）、`white`、`purple`、`blue`、`green`、`black`、`orange`：按原片选 |
| `sleeve` | `labcoat`（白大褂）、`dark`、`blue`、`none`（露出小臂）；`sleeveColor` 可覆盖颜色 |
| `at` + `anchor` | 把手上的哪个点放到 `at`：`wrist`、`palm`（掌心）、`pinch`（拇指与食指之间，捏玻璃棒、滴管、移液管）、`index_tip`、`grip`（握持物体的中轴线：把 `at` 放在烧杯/瓶颈的轴线上） |
| `fingers` / `palm` | 手指伸直时指向的方向、掌心朝向（世界坐标，会自动正交化） |
| `grip` | `relaxed`、`open`、`flat`、`pinch`、`tripod`、`cylinder`、`point`、`fist`、`hook`；`cylinder`/`hook` 需要 `radius`（米），手指会自动贴到圆柱表面 |
| `amount` | 0–1，从 `relaxed` 过渡到该握法 |
| `elbow` / `shoulder` | 小臂和袖子朝哪里伸出画面。按原片里手臂从哪条画面边进来设置 |
| `visible` | 手不在画面里时设 `false` |


## 玻璃器皿（v6 新增，`src/glassware.ts`）

判分反复抱怨「烧杯/烧瓶缺失或被压成一张纸片」「容器是空的」——这是物体完整性里最大的一类。**不要自己用圆柱拼玻璃器皿**，用这些规范件；**凡是装东西的容器，都给它加 liquid 子件**。

```ts
import { createBeaker, createFlask, createGraduatedCylinder, createPetriDish } from './kit/glassware';

const beaker = createBeaker({ radius: 0.032, height: 0.07, level: 0.4 });
beaker.position.set(0.05, 0.0, 0.02);          // 原点在容器底部中心，直接落在台面 y=0 上
scene.add(beaker);
registerEntity(beaker, { id: 'beaker_1', type: 'beaker' });
beaker.fill.setLevel(0.7);                      // 每帧可动画：液面上升/下降
beaker.fill.setColor(0xf5e98a);                 // 液体颜色
```

| 构件 | 参数（米） | 典型规格 |
|---|---|---|
| `createBeaker` | `radius 0.032`, `height 0.070` | 100 mL 直壁烧杯，带唇口 |
| `createFlask` | `radius 0.042`, `height 0.095`, `neck 0.030` | 250 mL 锥形瓶 |
| `createGraduatedCylinder` | `radius 0.014`, `height 0.190` | 100 mL 量筒，带底座与刻度 |
| `createPetriDish` | `radius 0.045`, `height 0.012` | 培养皿，带皿壁 |
| `createRoundFlask` | `radius 0.043`, `neck 0.035` | 圆底烧瓶（球体+直颈） |
| `createFunnel` | `radius 0.035`, `height 0.045`, `stem 0.075`, `paper true` | 漏斗，默认带折好的滤纸；柄在原点下方 |

**规则**：
1. 参考片里出现的每个玻璃容器都用对应构件，不要漏、不要用纸片/平面代替。
2. 容器里有液体/固体时，必须给 `level` 并逐帧更新——**空容器是判分明确扣分的项**。
3. 每个容器 `registerEntity`，并在 `installLwmState` 的 `state()` 里报告 `liquidLevel` 与 `color`。


## `expect.json` 的 `glassware_components` 是**强制清单**（v6d）

v6c 只写类别，于是 agent 用「任意玻璃器皿」满足检查——审计显示 **58% 的失分是「类别对、种类错」**（试管→漏斗、分液漏斗→烧杯）。v6d 起，`project/input/expect.json` 会额外给出 `glassware_components`：

```json
{ "categories": ["glassware", "liquid", "hand"],
  "glassware_components": ["createTestTube", "createBeaker"] }
```

**规则**：这个列表里的每个函数都必须**至少调用一次**，并且**不允许互相顶替**。

| caption 里的名字 | 应当调用 |
|---|---|
| glass test tube | `createTestTube` |
| beaker | `createBeaker` |
| Erlenmeyer / conical flask | `createFlask` |
| round-bottom flask | `createRoundFlask` |
| volumetric flask | `createVolumetricFlask` |
| separatory / dropping / addition funnel | `createSeparatoryFunnel` |
| vial / dropper bottle | `createVial` |
| petri / shallow dish | `createPetriDish` |
| graduated cylinder | `createGraduatedCylinder` |
| plain glass tube / burette / condenser | `createGlassTube` |

**注册类型**：`createTestTube` → `test_tube`，`createVial` → `vial`，`createVolumetricFlask` → `volumetric_flask`，`createSeparatoryFunnel` → `separatory_funnel`，`createGlassTube` → `glass_tube`。
| glass funnel | `createFunnel` |

precheck 会静态扫描场景源码：列表里任何一个函数没出现，就报 `objects: expect.json lists … but the scene never calls …`。


## 玻璃器皿尺寸：不要覆盖默认值，除非参考片确实不同（v6e）

构件的默认尺寸是按真实实验室玻璃器皿标定的。**大多数情况下直接用默认值**。

| 构件 | radius | height | neck / stem |
|---|---|---|---|
| createBeaker | 0.032 | 0.070 | — |
| createFlask | 0.042 | 0.095 | neck 0.030 |
| createRoundFlask | 0.043 | — | neck 0.035 |
| createGraduatedCylinder | 0.014 | 0.190 | — |
| createPetriDish | 0.045 | 0.012 | — |
| createFunnel | 0.035 | 0.045 | stem 0.075 |
| createTestTube | 0.008 | 0.075 | — |
| createVial | 0.011 | 0.045 | — |
| createVolumetricFlask | 0.038 | — | neck 0.055 |
| createSeparatoryFunnel | 0.033 | 0.052 | stem 0.075 |
| createGlassTube | 0.004 | 0.120 | — |

**precheck 会检查尺寸**：超出默认值约 `[0.5×, 2.2×]` 会报 `glassware size: ...`。

**如果 `expect.json` 里有 `size_hints`**，说明 caption 明确写了大小：

```json
{ "glassware_components": ["createBeaker"], "size_hints": { "createBeaker": "large" } }
```

- `"large"` → 用默认值的 **1.5–2×**（precheck 要求至少 1.2×）
- `"small"` → 用默认值的 **0.5–0.7×**（precheck 要求至多 0.85×）

**实测教训**：把试管设成 19.6 cm、漏斗设成 16.6 cm 这种值，judge 会直接抱怨 "rendered far too long, extending out of frame"，分数掉一格。而真实的 3 L 大烧杯（约 24 cm 高）是合法的，守卫对烧杯高度放宽到了 3.6×。

## 场景接口（必须）

```ts
// 每个实物和每只手建好后登记一次；type 只能取 kit/entityTypes.ts 里的词（实在没有用 'other' 并写 label）
registerEntity(beakerGroup, { id: 'beaker_1', type: 'beaker' });
registerEntity(right.root, { id: 'hand_right', type: 'hand' });
// main.ts 里，在 __RENDER_AT__ 定义之后调用一次：
installLwmState({ scene, camera, renderer, duration: DURATION, renderAt: (t) => drawAt(t),
  state: (t) => ({ beaker_1: { liquidLevel: level(t), color: '#f5e98a' } }),   // 承载实验状态的量
  holding: (t) => ({ hand_right: t > 1.4 ? 'beaker_1' : null }) });
```

审核脚本会读 `window.__LWM_STATE__(t)`（每个实体的类型、画面框、状态、手握着什么）和 `window.__RENDER_ID__(t)`（逐实体着色的 ID 图），所以 id、type 要和画面一致。交付前运行 `python3 /opt/lwm-kit/tools/precheck.py`（画面里没有手加 `--no-hands`），不输出 `"ok": true` 不能交付。

`hand.point('pinch' | 'grip' | 'palm' | 'index_tip' | 'thumb_tip' | 'middle_tip')` 返回当前姿态下该点的世界坐标，用来把玻璃棒、滴管挂在手上（每帧把物体放到 `point('pinch')`）。

## 规则（goal 里也会写）

1. 原片里出现的每只手都用 `createLabHand`；不出现手就不加。
2. 禁止自建手部几何体；禁止机器人、机械臂、夹爪、躯干、头部。
3. 手套颜色、袖子颜色按原片；手的位置、朝向、握法、进出画面的时间跟随原片。
4. 交付前运行 `python3 /opt/lwm-kit/tools/precheck.py`，不通过不能交付。


## v4 新增（2026-11-24）

```ts
import { createLabHand, createLabBody } from './kit/labHand';

// 1. 手腕转动：在姿态或关键帧里加 wristTwist（弧度，绕手指方向旋转），倾勺、倒瓶、搅拌时用
right.track([{ t: 1.0, ...pose, wristTwist: 0 }, { t: 1.4, ...pose, wristTwist: 0.6 }]);

// 2. 手持物体：抓住的瞬间 hold，放手时 release。持有期间物体由手摆放、随手运动，不要自己再动画它
right.hold(spoon, { at: 'grip', toolPoint: [0, -0.06, 0], toolAxis: [0, 1, 0] });   // 握柄：物体局部 toolPoint 落在掌心握持轴上
right.hold(rod,   { at: 'pinch', toolPoint: [0, 0.08, 0] });                           // 捏：沿手指方向
// along: 'across'（默认，握持轴横穿掌心）| 'fingers'（pinch 默认，沿手指）；roll 绕握持轴旋转物体
right.release(spoon);

// 3. 画面里能看到人的躯干/胸口/肩/头时加身体，并把肩点传给手，袖子才会接到身体上
const body = createLabBody({ coat: 'labcoat' });
scene.add(body.root); registerEntity(body.root, { id: 'body_1', type: 'body' });
body.setPose({ chest: [0, 0.25, -0.45], facing: [0, 0, 1], lean: 0.2 });
right.setPose({ ...pose, shoulder: body.shoulder('right').toArray() as [number, number, number] });
```


// 4. 手臂用 IK 摆，别自己造肘点：直接把手腕世界坐标交给 arm()，它按上臂 0.28 m、前臂 0.26 m
//    解出肘点并向外下方弯（直管状的长手臂是判分里最常被扣的一条）
const { elbow, shoulder } = body.arm('right', [0.05, 0.12, 0.10]);
right.setPose({ at: [0.05, 0.12, 0.10], anchor: 'pinch', fingers: [0, -0.3, -1], palm: [0, -1, 0], elbow, shoulder });

precheck 新增检查：相机锁定（参考片运镜时加 `--camera-moves`）、物体连续性（相邻帧跳 >4 cm 两次以上即失败）、持握一致性（hold 的物体相对手的距离漂移 >2 cm 即失败；holding() 声明了但没 hold 也失败）。

## 开发与验证

```bash
python3 tools/glb2ts.py assets src/handData.ts        # 重新生成数据（只在换网格时需要）
bash run_demo.sh /data1/tsq/lab-hand-dev               # H2：在 media2threejs 镜像里编译 + 截样图
```
