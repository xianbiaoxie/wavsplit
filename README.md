# wavsplit

把一段长录音（16-bit PCM WAV）切成多段编号文件，每段可选淡入淡出。
面向氛围频道创作者：录一整晚雨声 / 海浪 / 壁炉，切成固定时长的多期素材，
不用开 DAW。纯 Python 标准库，零依赖。

## 功能

- **按固定时长切分**：如每 10 分钟一段，最后一段可以短于设定时长。
- **按指定时间点切分**：在给定的时间点下刀，如 `1:30`、`4:00`。
- **每段淡入淡出**：线性淡入 / 淡出，段首段尾落在静音点，拼接播放不爆音。
- **编号输出**：`rain_001.wav`、`rain_002.wav`……位数随段数自动对齐。
- **不覆盖**：原文件永不修改；任一输出文件已存在时整体拒绝、先不写任何文件。
- **dry-run 预览**：先打印切分计划（每段起止时间、时长、输出路径），不写文件、连输出目录都不建。
- **流式处理**：逐段逐块读写，几小时的录音也不会吃满内存；保留原声道数与采样率。

## 用法

需要 Python 3.10+，无需安装任何包。

```bash
# 每 10 分钟一段，每段 2 秒淡入 + 2 秒淡出
python3 wavsplit.py rain.wav --segment 10:00 --fade-in 2 --fade-out 2

# 先预览切分计划，确认无误再去掉 --dry-run
python3 wavsplit.py rain.wav --segment 600 --dry-run

# 在指定时间点切分（可重复 --at，也可逗号分隔）
python3 wavsplit.py rain.wav --at 1:30 --at 4:00 --out-dir episodes/
python3 wavsplit.py rain.wav --at 90,240
```

默认输出到输入文件旁的 `<文件名>_split/` 目录，如 `rain_split/rain_001.wav`。

输出示例：

```
  1. 00:00:00.000 -> 00:10:00.000 (600.000s)  wrote rain_split/rain_001.wav
  2. 00:10:00.000 -> 00:20:00.000 (600.000s)  wrote rain_split/rain_002.wav
2 segment(s), 00:20:00.000 total
```

### 参数

| 参数 | 说明 |
|---|---|
| `input` | 输入 WAV（16-bit PCM、未压缩），必填 |
| `--segment TIME` | 固定段长，如 `600`、`10:00`、`0:10:00`；与 `--at` 二选一 |
| `--at TIME` | 切分时间点，可重复或逗号分隔；与 `--segment` 二选一 |
| `--fade-in SECONDS` | 每段开头的线性淡入时长，默认 `0` |
| `--fade-out SECONDS` | 每段结尾的线性淡出时长，默认 `0` |
| `--out-dir DIR` | 输出目录，默认 `<输入名>_split/`（与输入同目录） |
| `--prefix NAME` | 输出文件名前缀，默认用输入文件名 |
| `--dry-run` | 只打印切分计划，不写任何文件 |
| `--version` | 显示版本 |

时间写法：纯秒数（`90`、`90.5`）、`分:秒`（`1:30`）、`时:分:秒`（`1:02:03.5`）。

退出码：`0` 成功；`2` 参数或输入不合法（原因打印到 stderr）。

### 作为库导入

```python
from wavsplit import split_wav

plan = split_wav(
    "rain.wav",
    segment_seconds=600,   # 或 split_points=[90, 240]
    fade_in=2,
    fade_out=2,
    # output_dir="episodes", prefix="rain-ep", dry_run=True,
)
for seg in plan:
    print(seg.index, seg.start_seconds, seg.end_seconds, seg.output_path)
```

`split_wav` 返回 `SegmentPlan` 列表；输入不合法抛 `WavSplitError`，
输出已存在抛 `FileExistsError`（且不写任何文件）。

## 限制

- 只支持 **16-bit PCM、未压缩** WAV；8/24/32-bit、浮点、压缩 WAV 会被明确拒绝，
  请先用 ffmpeg 等工具转成 16-bit PCM（如 `ffmpeg -i in.wav -c:a pcm_s16le out.wav`）。
- 不做格式转换、不改采样率 / 声道数、不做响度处理——只切分和淡入淡出。
- 淡入淡出为线性曲线；淡入（出）时长超过某一段长度时按该段长度截断，
  两者重叠时增益相乘。段首第一帧与段尾最后一帧增益为 0。
- 切分点按采样帧取整（最近帧）；切分点必须落在录音内部且互不重复。
- 不覆盖任何已有文件，也没有强制覆盖开关——换 `--out-dir` / `--prefix`
  或手动删掉旧输出再跑。
- 中途失败（如磁盘满）会删掉本次已写出的半成品，不留残缺的一套文件。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试用标准库自行生成 WAV，覆盖：按时长切分的段数 / 时长、按时间点切分、
淡入淡出端点、dry-run 不写文件、拒绝非 16-bit、拒绝覆盖（含覆盖原文件）、
立体声保留、CLI 行为。

## 许可

MIT，见 [LICENSE](LICENSE)。
