# CodeMotion

面向 Three.js、Blender 等代码生成三维场景、动画和视频任务的模型研发项目。

## 入口

- [多模态轨迹导出](src/codemotion/trajectory/README.md) 从会话和压缩抓包生成 ms-swift 样本，逐行追溯原片、工具调用和图片。
- [Qwen4-35B-A3B 训练](exp/qwen4-sft/README.md) 在 H5 上准备 256K 拼包、启动全参训练并记录私有指标。
- [多客户端白模实验](exp/harnesses/README.md) 在 Codex、OpenCode 和 dsh 中接入白模任务、抓包和交付检查。
- [Claude Code 的目标检查与多智能体委派](exp/claude-delegation/README.md) 对照两个客户端版本的工作流提示、子会话和结果回收。
- [H4 调优批次](exp/v8f/README.md) 管理 256 并发的 Claude Code 真实任务。
- [Codex 跨会话通信](exp/codex-sessions/README.md) 演示启动、插话、排队和回执。

## 工作区

- 本机只保存源码、轻量配置、脚本和文档，不下载数据、运行产物、模型或镜像包。
- H4/H5 服务器项目目录：`/data/data1/lwm_workspace/gsy/codemotion/`。
- 可复用实现位于 `src/codemotion/`。实验使用 `exp/<run_id>/`，产物位于 `data/deepseek-v41-flash-1214/<run_id>/`。调度器按客户端和模型分目录。输入视频以清单引用。
- 训练输出保存在 `output/<数据批次>/<Swift版本>/`。公共镜像包放入 `env/`，有修改的环境和构建记录放入 `env/<run_id>/`。相同镜像只保存一份。
- 公共管线 `/data/data1/lwm_workspace/public/whitebox-pipeline-v7z-20261211/` 仅供参考。这里的工作流在 CodeMotion 内独立维护。DeepInfer 服务的 socket 和常驻状态位于 `public/env/deepinfer-runtime/{h4,h5}/`。

后续通过 GitHub 同步本机、H4 和 H5 的代码。数据与产物不通过 Git 或本机中转；Git 忽略规则不阻止其他复制工具，传输时也必须只选代码文件。

## 凭据

服务器端 ModelScope 凭据可使用 SDK 的用户级存储或项目下的 `.secrets/modelscope/token`。SwanLab 凭据在 H5 的 `~/.config/codemotion/swanlab.token`。令牌文件权限为 0600，禁止把密钥写入 Git、镜像、命令参数、实验记录或训练数据。
