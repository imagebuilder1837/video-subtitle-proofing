# 工作稿交接

以下示例以工作台根目录为基准。把项目名、篇号和编辑者 `proof-a` 换成本次任务的实际值。

## 领取或续做

```sh
sh bin/proof.sh begin 20261216_讲座 001 --owner proof-a
```

`begin` 返回工作目录。编辑其中的 `稿件.md` 和 `记录.json`。中断后先检查 `审校/001/session.json` 中的编辑者和 `tag`，回到 `审校/001/工作/<tag>/` 续做。

项目内的 `音频稿/001.json` 和 `画面稿/001.json` 保存最新机器材料。领取后查看工作台 `.cache/20261216_讲座/001/` 下的 `changes.json` 和 `compare.json`。前者的 `body` 和 `materials` 分别列出相对上次确认的正文改动和机器文字差异，后者的 `rows` 保存逐句对照。`voice` 是按文字相似度分配的语音摘录，`voice_range` 标出相关语音段的范围，精确边界以原片为准。

## 记录实际检查

通读全文后将 `read` 设为 `true`，在 `method` 说明检查范围。`checks` 记录实际核查的时段、方式和结果，`notes` 保存随成稿交付的校订依据。时间单位为秒。以下示例记录一处字幕中断后的补录。

```json
{
  "read": true,
  "method": "全文审读，按疑点回听",
  "checks": [
    {"t": 1963, "end": 1968, "kind": "听音", "result": "字幕中断，原声说完了后半句"}
  ],
  "notes": [
    {"t": 1965.5, "end": 1966.49, "type": "原声补录", "text": "称为民国时代"}
  ],
  "open": []
}
```

- `notes` 继承上次提交的条目。改动相应正文时逐条复核。疑点先放入 `open`，解决后把判断移入对应记录。
- 编者注条目的 `type` 填“编者注”，`text` 保留原句和说明，`source` 写可靠出处。
- 成稿配图存入 `成稿/配图/<篇号>/`，用相对路径嵌入。需要单独定位的题板和图片，在 `notes` 添加“标题”或“配图”条目。`text` 填题板原文或图注，`t` 填原片秒数，配图的 `source` 与 Markdown 图片路径一致。

## 提交与验收

解决全部疑点并核实配图后，用领取时的编辑者标识提交。局部检查保留实际范围，完成全文审读后再提交整篇。

```sh
sh bin/proof.sh finish 20261216_讲座 001 --owner proof-a
sh bin/proof.sh verify 20261216_讲座 001
```

编辑期间成稿、素材或处理依据发生变化时，执行 `sh bin/proof.sh shelve 20261216_讲座 001 --owner proof-a` 交还篇目，保留工作目录。先用 `status` 确认待处理阶段，按需运行 `prepare`，再重新领取并以最新正文为基础合并改动。

`verify` 返回低匹配行数 `low_confidence`。结合 `index.json` 中的时间和 `confidence` 检查可疑位置。定位集中或缺失时，用 `sync --rebuild` 重建并复查原句和时间码。

本批验收后由负责人运行 `sh bin/proof.sh summary 20261216_讲座` 更新总览。需要逐句查阅时再用 `report` 导出对照。
