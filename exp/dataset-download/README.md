# 下载和读取 Lab Video Curated

在 H4 的 CodeMotion 根目录运行。H4 和 H5 共用 `/data/data1/lwm_workspace/public/dataset/`。每个快照独立存放，保留 [ModelScope 仓库](https://www.modelscope.cn/datasets/Lab-World-Model/lab-video-curated) 的全部目录、分片和历史索引。本地额外提供一个解压好的 `catalog.sqlite`，用于直接查当前发布的媒体。

## 下载

H4 已安装 Python 3、`modelscope-hub` 和 `zstd`。令牌从本项目私有目录读取。运行时不要把令牌写入命令行、日志和 Git。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion
stamp=$(TZ=Asia/Shanghai date +%Y%m%dT%H%M%S%z)
rev=${CATALOG_COMMIT:?set the full catalog commit ID}
run=exp/dataset-download/runs/$stamp
mkdir -m 700 -p "$run"
nohup python3 -Bu exp/dataset-download/snapshot.py "$stamp" "$rev" \
    >"$run/download.log" 2>&1 </dev/null &
echo $! >"$run/download.pid"
cat "$run/progress.json"
```

`CATALOG_COMMIT` 是包含 `metadata/catalog.json` 的 40 位仓库提交号。首次下载会记录这个提交的全库文件清单，按目录中指定的 `media_revision` 核对媒体分片。当前目录使用的分片取自媒体提交，其余文件取自仓库提交。新版本使用新的时间戳。

目录和分片索引准备好后会生成 `progress.json`。下载完成后检查 `complete.json`。断线不影响后台下载。中断后使用相同的 `stamp` 和 `rev` 重跑，可继续未完成的下载。已发布的文件按清单长度复用。半成品和日志留在 `runs/<时间戳>/`。

## 从目录库读取

有效数据以 `videos` 视图为准。每条视频用 `(clip_id, variant)` 定位，`variant` 可为 `selected`、`clean` 或 `sr`。同一切片可有多个版本。一个样本只需一个版本时，先指定选择规则。按 `raw_id` 或 `(platform, source_group)` 划分训练集与留出集。

```python
from contextlib import closing
from pathlib import Path
import os
import sqlite3

root = Path(os.environ["SNAPSHOT"]).resolve()
with closing(sqlite3.connect((root / "catalog.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
    clip, remote, offset, size, frames = db.execute("""
        SELECT clip_id, remote, byte_offset, bytes, frames FROM videos
        WHERE variant='selected' ORDER BY clip_id LIMIT 1
    """).fetchone()

with (root / remote).open("rb") as shard:
    shard.seek(offset)
    mp4 = shard.read(size)
assert len(mp4) == size
print(clip, frames, len(mp4))
```

运行示例前，设置 `export SNAPSHOT="/data/data1/lwm_workspace/public/dataset/lwm-video-curated-$stamp"`。处理整批时按 `remote, byte_offset` 排序，同一分片只打开一次。训练片段时长按 `frames / fps` 计算，规格来自 `metadata/catalog.json`。追溯至平台原视频时，分别给 `start` 和 `end` 加上 `offset_seconds`。

历史 TAR 可能包含已被筛掉的成员，文件名也可能沿用旧编号。按偏移读取时无需解开全部 TAR。旧的 `extract-selected.py` 面向早期快照，会删除解开的 TAR，不能用于新版目录。

## 检查下载的媒体

[inspect_catalog.py](inspect_catalog.py) 使用 PyAV 读取当前目录引用的每条视频，检查 TAR 偏移、文件长度、画幅、帧率、视频采样数、时长和逐帧显示时间。它不转码，不写入数据集，也不执行画面内容评估。

```bash
docker run --rm --network=none --runtime=runc --read-only --pull=never \
    --user "$(id -u):$(id -g)" --cpus=5 --memory=5g \
    -v "$SNAPSHOT:/dataset:ro" \
    -v "$PWD/exp/dataset-download/inspect_catalog.py:/check.py:ro" \
    --entrypoint python3 lwm-swift:qwen4-validated-deps-261208 \
    -B /check.py /dataset --workers 5 >"$run/tracks.jsonl"
```

退出码 0 表示全部引用检查通过，1 表示发生检查错误，2 表示还有分片未下载。每个分片一行，`active` 是当前目录的记录数，`members` 是 TAR 内的实际文件数，`renamed` 记录文件名与当前切片 ID 不同的数量。可将相同版本此前的成功检查结果只读挂入容器，再通过 `--prior` 指定其路径，以增量检查后续分片。
