#!/usr/bin/env python3
"""Gate 2 (VLM) for whitebox vs reference, Qwen3.8 on local vLLM (image limit 2 per request).

Per item, two sheets at 2 fps over the whole clip (max 16 frames, timestamps burned in a corner strip, not on the image):
  /out/sheets/<id>.wb.jpg   whitebox frames, grid
  /out/sheets/<id>.ref.jpg  reference frames at the same times, grid
Calls:
  1. blind:   whitebox sheet only -> what objects, how many, what the hands do, what changes (no reference shown)
  2. compare: reference sheet + whitebox sheet + the blind description -> structured verdict
Step 2 runs twice (temperature 0 and 0.4); the item keeps the lower score and the union of listed problems.

Env: PORTS=31110,31111  OUT=/out  IDS=<file with ids>  CONC=16
Sheets are built by make_sheets() from (ref.mp4, wb.mp4) pairs listed in /out/pairs.jsonl: {"id","ref","wb"}.
"""
import asyncio, base64, json, os, subprocess
from pathlib import Path

import numpy as np
from openai import AsyncOpenAI

OUT = Path(os.environ.get("OUT", "/out"))
PORTS = [int(p) for p in os.environ.get("PORTS", "31110,31111").split(",")]
CONC = int(os.environ.get("CONC", "16"))
clients = [AsyncOpenAI(base_url=f"http://127.0.0.1:{p}/v1", api_key="x", timeout=600) for p in PORTS]
CELL_W, CELL_H, COLS, MAXF = 384, 216, 4, 16

BLIND = """这张图是一段实验操作 3D 白模动画按时间顺序取的帧（从左到右、从上到下；每格上方白条里的秒数是审核时加的，不是画面内容）。白模是简化渲染：物体是纯色、简单形状。
不要猜测这是哪个实验，只描述你看到的：
1. 物体清单：每种物体的种类、数量、颜色、大致位置（左/中/右、前/后）。看不出是什么的，写“不可辨认的物体（形状、颜色）”。
2. 手：有几只手，戴不戴手套、什么颜色，每只手在什么时候做了什么（拿起、握住、倾倒、搅拌、放下、离开画面）。
3. 物体状态变化：液面高低、颜色变化、出现沉淀/气泡/烟，在什么时候。
4. 机位：俯视/平视/斜视，近景/中景/远景，镜头是否移动。
5. 画面里有没有平面文字（字幕、标签文字、数字）。
只输出 JSON：{"objects": [...], "hands": [...], "changes": [...], "camera": "...", "text_seen": true/false}"""

COMPARE = """图 1 是真实实验视频按时间取的帧，图 2 是同一时刻的 3D 白模帧（从左到右、从上到下；每格上方白条里的秒数是审核时加的，不属于任何一段视频，判断叠层时不要算它）。白模会作为视频生成模型的结构参考：生成模型严格照着白模的物体、位置、动作和机位去画真实视频，所以白模里多出、缺少、替换、错位、动作时间不对的东西，都会直接变成成品里的错误。
白模的手统一用一种标准人手模型（肤色或纯色手套、带袖子，不画躯干）。只要位置、握法和进出画面时间跟真实视频一致，就不算替换；但出现机器人、机械臂、夹爪或躯干，照常记为错误。

另一个审核员只看白模（没看真实视频）写下了这份描述：
{blind}

白模是简化渲染，外观交给生成模型：材质、纹理、光照、衣服图案、背景细节、非状态物体的颜色深浅，都不算错误，不要写。只有承载实验状态的颜色（液体、溶液变色、沉淀、指示剂、手套颜色）才算。

请严格审核，默认怀疑：
- 先列出真实视频里的主要物体、手的动作和状态变化（按时间）。
- 再逐项对照白模：物体种类/数量/位置/颜色，手的数量/位置/握法/动作时间，状态变化（液面、颜色、沉淀），机位。
- 盲审描述里没提到、或描述成“不可辨认”的真实主要物体，说明白模里它不可辨认，记入 unrecognizable。
- 动作时间：同一个动作在白模里早或晚超过约 0.5 秒，记入 timing_mismatch。

输出 JSON：
- missing_in_proxy: 真实有、白模没有的主要物体
- extra_in_proxy: 白模有、真实没有的物体（含被替换成别的东西）
- unrecognizable: 白模里有但看不出是什么的主要物体
- position_mismatch: 位置/朝向明显不对的物体
- hand_mismatch: 手的数量、位置、握法、握持对象不对的地方
- motion_mismatch: 动作缺失或做错
- timing_mismatch: 动作时间明显错开
- state_mismatch: 液面、颜色、沉淀等状态不对
- camera_mismatch: 机位/景别/视角明显不一致则 true
- proxy_cut: 白模帧之间出现了换镜头/跳切（场景或机位突然整体改变）则 true
- text_in_proxy: 白模里有平面文字则 true
- target_overlay: 真实视频有字幕/水印/台标/角标等后期叠层则 true
- target_live_action: 真实视频是真人实拍实验（不是动画/录屏）
- target_single_shot: 真实视频这些帧是同一连续镜头
- score: 0–5。5=物体、位置、手、动作及其时间、状态、机位都一致；4=只有小配件或细节差异；3=一个主要物体或一个主要动作有问题；2=两处以上主要问题；1=大部分对不上；0=无关。任一主要物体缺失/多出/替换，或机位不一致，或白模有跳切，score 不得高于 3。
- reason: 30 字内最关键的问题
只输出 JSON。"""

LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {"type": "object", "properties": {
    "real_summary": {"type": "string"},
    "missing_in_proxy": LIST, "extra_in_proxy": LIST, "unrecognizable": LIST, "position_mismatch": LIST,
    "hand_mismatch": LIST, "motion_mismatch": LIST, "timing_mismatch": LIST, "state_mismatch": LIST,
    "camera_mismatch": {"type": "boolean"}, "proxy_cut": {"type": "boolean"}, "text_in_proxy": {"type": "boolean"}, "target_overlay": {"type": "boolean"},
    "target_live_action": {"type": "boolean"}, "target_single_shot": {"type": "boolean"},
    "score": {"type": "integer", "enum": [0, 1, 2, 3, 4, 5]}, "reason": {"type": "string"}},
    "required": ["real_summary", "missing_in_proxy", "extra_in_proxy", "unrecognizable", "position_mismatch", "hand_mismatch",
                 "motion_mismatch", "timing_mismatch", "state_mismatch", "camera_mismatch", "proxy_cut", "text_in_proxy", "target_overlay",
                 "target_live_action", "target_single_shot", "score", "reason"],
    "additionalProperties": False}
BLIND_SCHEMA = {"type": "object", "properties": {
    "objects": LIST, "hands": LIST, "changes": LIST, "camera": {"type": "string"}, "text_seen": {"type": "boolean"}},
    "required": ["objects", "hands", "changes", "camera", "text_seen"], "additionalProperties": False}
LISTS = [k for k, v in SCHEMA["properties"].items() if v.get("type") == "array"]
BOOLS_BAD = ["camera_mismatch", "proxy_cut", "text_in_proxy", "target_overlay"]


def duration(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def grab(path, times):
    import cv2
    out = []
    for t in times:
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                              "-vf", f"scale={CELL_W}:{CELL_H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                             capture_output=True).stdout
        a = np.frombuffer(raw, np.uint8)
        out.append(a[: CELL_W * CELL_H * 3].reshape(CELL_H, CELL_W, 3) if a.size >= CELL_W * CELL_H * 3
                   else np.zeros((CELL_H, CELL_W, 3), np.uint8))
    return out


def sheet(frames, times, path):
    import cv2
    rows = (len(frames) + COLS - 1) // COLS
    LH = 20                                   # label strip above each frame, outside the picture
    g = np.full((rows * (CELL_H + LH + 6), COLS * (CELL_W + 6), 3), 255, np.uint8)
    for i, (f, t) in enumerate(zip(frames, times)):
        y, x = (i // COLS) * (CELL_H + LH + 6), (i % COLS) * (CELL_W + 6)
        cv2.putText(g, f"{t:4.1f}s", (x + 2, y + 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        g[y + LH:y + LH + CELL_H, x:x + CELL_W] = f
    cv2.imwrite(str(path), g, [cv2.IMWRITE_JPEG_QUALITY, 88])


def make_sheets(rec):
    """Two sampling phases: phase 0 at (i+0.25)/n, phase 1 at (i+0.75)/n of the clip, so the two reviews see different
    frames (independent evidence) and together cover 4 fps."""
    d = OUT / "sheets"; d.mkdir(parents=True, exist_ok=True)
    dur = min(duration(rec["ref"]), duration(rec["wb"]))
    n = min(MAXF, max(4, int(dur * 2)))
    for ph, off in ((0, 0.25), (1, 0.75)):
        wbp, refp = d / f"{rec['id']}.p{ph}.wb.jpg", d / f"{rec['id']}.p{ph}.ref.jpg"
        if wbp.exists() and refp.exists():
            continue
        times = [dur * (i + off) / n for i in range(n)]
        sheet(grab(rec["wb"], times), times, wbp)
        sheet(grab(rec["ref"], times), times, refp)


def b64(p):
    return "data:image/jpeg;base64," + base64.b64encode(Path(p).read_bytes()).decode()


async def ask(k, content, schema, name, temp, max_tokens):
    for attempt in range(3):
        try:
            r = await clients[k % len(clients)].chat.completions.create(
                model="q38", temperature=temp, max_tokens=max_tokens,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                messages=[{"role": "user", "content": content}],
                response_format={"type": "json_schema", "json_schema": {"name": name, "schema": schema}})
            return json.loads(r.choices[0].message.content)
        except Exception as e:  # noqa: BLE001
            err = repr(e)[:200]
            k += 1
            await asyncio.sleep(2)
    raise RuntimeError(err)


async def judge(rec, k, sem):
    i = rec["id"]
    async with sem:
        try:
            await asyncio.to_thread(make_sheets, rec)
            S = OUT / "sheets"
            blind = await ask(k, [{"type": "image_url", "image_url": {"url": b64(S / f"{i}.p0.wb.jpg")}},
                                  {"type": "text", "text": BLIND}], BLIND_SCHEMA, "blind", 0, 1200)
            prompt = COMPARE.replace("{blind}", json.dumps(blind, ensure_ascii=False))
            runs = []
            for ph in (0, 1):
                content = [{"type": "image_url", "image_url": {"url": b64(S / f"{i}.p{ph}.ref.jpg")}},
                           {"type": "image_url", "image_url": {"url": b64(S / f"{i}.p{ph}.wb.jpg")}},
                           {"type": "text", "text": prompt}]
                runs.append(await ask(k + ph, content, SCHEMA, "review", 0.0, 2500))
            out = {"id": i, "blind": blind, "runs": [{"score": r["score"], "reason": r["reason"]} for r in runs]}
            lo = min(runs, key=lambda r: r["score"])
            out.update({k2: lo[k2] for k2 in SCHEMA["properties"]})
            for key in LISTS:
                seen, merged = set(), []
                for r in runs:
                    for x in r[key]:
                        if x not in seen:
                            seen.add(x); merged.append(x)
                out[key] = merged
            for key in BOOLS_BAD:
                out[key] = any(r[key] for r in runs)
            out["target_live_action"] = all(r["target_live_action"] for r in runs)
            out["target_single_shot"] = all(r["target_single_shot"] for r in runs)
            out["score_spread"] = max(r["score"] for r in runs) - lo["score"]
            return out
        except Exception as e:  # noqa: BLE001
            return {"id": i, "error": repr(e)[:300]}


async def main():
    recs = [json.loads(l) for l in open(OUT / "pairs.jsonl")]
    if os.environ.get("IDS"):
        keep = set(Path(os.environ["IDS"]).read_text().split())
        recs = [r for r in recs if r["id"] in keep]
    outp = OUT / os.environ.get("JUDGE_OUT", "gate2.jsonl")
    done = set()
    if outp.exists():
        done = {json.loads(l)["id"] for l in open(outp) if '"error"' not in l}
    todo = [r for r in recs if r["id"] not in done]
    print("todo", len(todo), "done", len(done), flush=True)
    sem = asyncio.Semaphore(CONC)
    with open(outp, "a") as f:
        for n, t in enumerate(asyncio.as_completed([judge(r, k, sem) for k, r in enumerate(todo)])):
            d = await t
            f.write(json.dumps(d, ensure_ascii=False) + "\n"); f.flush()
            if n % 10 == 0:
                print(n, flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
