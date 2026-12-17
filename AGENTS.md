# 视频文案校对工作台

## 校对任务

- 视频校对、续做、局部复核和对照交付使用 [subtitle-proofing](.agents/skills/subtitle-proofing/SKILL.md)。先确定目标项目、篇目和用户指定的范围。
- 进入具体项目时读取该项目已有的 `AGENTS.md` 和 `GLOSSARY.md`。项目特有的格式、专名和例外保存在项目内。
- 校对任务只操作项目和临时工作区。能力有缺口时，先用项目方案完成交付，再提出通用改进建议。修改公共工作台需单独获得开发授权。
- 随项目备份发布、恢复和续做需要的脚本。一次性探索、调试和验证脚本放入工作台缓存。

## Documentation

使用或修改相关知识时同步查阅和维护对应文档。积累了实际内容再建文件。

- [README.md](README.md) 供初次使用者入门，仅在用户明确要求时修改。
- [docs/user/](docs/user/workflow.md) 按使用场景说明操作。
- [docs/product.md](docs/product.md) 说明产品定位、校对原则和能力边界。领域术语见 [GLOSSARY.md](GLOSSARY.md)。
- [docs/architecture.md](docs/architecture.md) 说明模块职责、入口、数据关系和关键流程。
- [docs/development.md](docs/development.md) 说明环境配置、测试与调试，依赖按名称列出。
- `docs/external/` 存放经过验证、可复用的外部系统知识。

## Work Records

开发变更的决策和跨会话进度记录在项目的 issue 跟踪系统中。仅在用户明确要求或已授权的 Skill 流程中更新。视频校对进度与依据保存在对应校对项目中。
