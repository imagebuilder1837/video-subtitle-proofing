# 开发环境

## 本机工具

工作台在 Windows 上运行，需要 Python、sh 和 FFmpeg。`ffmpeg` 与 `ffprobe` 从当前进程的 PATH 查找。以下路径相对于工作台根目录。

首次配置时，将 [tools.example.json](../tools.example.json) 复制为 `tools.local.json`，按本机安装位置填写三个路径。支持绝对路径、相对工作台根目录的路径和环境变量。

- `whisper` 指向 WhisperDesktop 的 `Whisper.dll`，通过 Windows GPU 接口运行。
- `model` 指向配套的 Whisper 多语言模型。
- `ocr` 指向 Umi-OCR 插件的 `PaddleOCR-json.exe`。工作台从同目录加载 `PPOCR_api.py`。

## 安装与检查

```sh
python -m venv venv
venv/Scripts/python.exe -m pip install -r requirements.txt
sh bin/proof.sh doctor
```

Python 依赖见 [requirements.txt](../requirements.txt)。`doctor` 输出实际解析到的路径和缺失项。若新装的 FFmpeg 出现在缺失项里，检查当前终端继承的 PATH。更换基础解释器或迁移工作台后，重新创建虚拟环境。

## 验证改动

```sh
venv/Scripts/python.exe -B -m unittest discover -s tests -v
```

更新本机识别工具后，选一段包含清晰口播和硬字幕的短视频，按[使用指南](user/workflow.md)登记并运行 `prepare`。对照原片检查音频稿的语言与时间码、画面稿的字幕范围和短句完整性。

验收恢复能力时使用项目副本。清理副本缓存后运行 `sync --rebuild`、`summary` 和 `verify`。核对成稿、审校记录和底本与备份一致。抽查历史链接、纯删除跨行关联、检查署名与轮次，确认旧版按时段登记的检查仍单列。

核对页的文件验收覆盖数据与模板。修改模板或导出数据后，另在浏览器中检查搜索、按实际来源筛选、跨篇跳转、原片回放与自动停止。用包含引用、表格、强调和删除线的稿件核对宽窄屏下的字词范围。

修改定位算法时，递增 [positioning.py](../src/positioning.py) 的定位版本，检查首次提交、手改、清缓存后三种情况下的首尾句命中时间。更改分篇导出数据时同步递增 [reports.py](../src/reports.py) 的导出版本。调整字幕检测时，使用同一片段和相同采样频率比较漏字、误字、重复行、候选画面数及耗时，另用只改一个数字的连续画面检查局部变化。
