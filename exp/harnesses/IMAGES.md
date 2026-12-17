# 迁移客户端镜像

H4、H5 已加载以下标签，均继承白模工具镜像。H4 的实际模型请求使用本机网关。H5 只检查了镜像与 CLI，训练仍在独立容器中运行。

| 标签 | 版本 | 镜像 ID 前缀 |
| --- | --- | --- |
| `codemotion:harness-codex` | 0.178.0 | `ad0e24dddc1a` |
| `codemotion:harness-opencode` | 1.19.6 | `5f8f00a304c8` |
| `codemotion:harness-opencode-v2` | 2.5.1 | `d55faf5bae05` |
| `codemotion:harness-dsh` | 0.3.0-rc.3 | `58430003b9a5` |

项目根目录下的 `env/harnesses/v8f-opencode-2.5.1/clients.tar.zst` 合并保存四种标签及 41 个不同镜像层，大小 1,967,336,179 字节。导出和导入记录分别在 `env/harnesses/v8f-opencode-2.5.1.log` 和 `env/harnesses/v8f-opencode-2.5.1/h5-import.log`。OpenCode 2.5.1 支持原生目标，1.19.6 用外层交付检查和原会话续跑。旧实验用的其他镜像仍在 H4。

在服务器的 `exp/harnesses` 目录运行。检查包内容只读取共享文件。导入时如本机存在同名不同版本，先给旧版本加独立标签并保留，再调整新标签的使用方式。

```bash
bash images.sh inspect v8f-opencode-2.5.1
bash images.sh load v8f-opencode-2.5.1
```

构建新版本后，用新目录名导出一次，避免重复保存公共层。镜像不含会话、模型、素材和密钥。启动方式及轨迹读取见[运行说明](README.md)。

```bash
bash build.sh codex opencode opencode-v2 dsh
name=clients-local-$(date -u +%Y%m%dT%H%M%SZ)
bash images.sh export "$name"
bash images.sh inspect "$name"
```
