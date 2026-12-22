# 可选文档工具

先按仓库约定确认真实文档根和授权范围。以下示例从目标仓库执行，`tool` 指向本 Skill 的 `scripts/project.py`。Python 3.9+ 和 PyYAML 6，或用 `uv run --script` 代替 `python3`。无脚本也可按主说明维护。不要在不可信目录或包含敏感数据的范围运行；预览会输出 Markdown 差异。

```sh
tool="$HOME/.agents/skills/project-orchestrator/scripts/project.py"
# 文档根须已存在。默认只预览；获准后在相同命令后追加 --write，再做下一步。
python3 "$tool" index --root docs
python3 "$tool" generate --root docs --kind project --id prj-backend --title 服务端能力 --path plan/backend/PROJECT.md
python3 "$tool" generate --root docs --kind pev --id pev-local --title 本地验证 --path plan/backend/local.md --parent prj-backend
python3 "$tool" validate --file docs/plan/backend/local.md
python3 "$tool" validate --root docs
python3 "$tool" index --root docs --check
python3 "$tool" reparent --root docs --id pev-local --parent null
```

- `generate` 在第一文档根创建。新节点为草案；省略 `--parent` 即独立，省略 `--id` 会生成随机 ID，预览后应带上返回的 ID。已有文件或重号拒绝覆盖。生成 PEV 复用同级 `plan-execute-verify/assets/outline-template.md` 的正文；没有该模板时停下核对。详细设计仍由 PEV 在同文档原位扩展。接管旧方案手工补头部，保留原正文和真实状态。
- `validate` 不写。单文件只检查标识，集合才检查双向归属、重号和环。状态不一致是核对提示。结构错误非零退出，先修正来源，不自动选择父子任一端覆盖。默认扫描每个根的 `plan/`、`archive/` 和根 README，包含归档，跳过软链。跨仓重复传 `--root` 并提供完整集合，缺仓不要删除引用。
- `index` 预览树、受管链接及差异；`--check` 在默认布局的受管区域缺失或过期时返回非零。`--write` 可建立三个索引。`generate`、`reparent` 也会同步全部指定根的受管导航。写前检查所有差异与授权，不能只看新建页。只刷新唯一、独占行的 `<!-- project-index:start -->` 至 `<!-- project-index:end -->` 之间内容，区内不放手写记录。无标记的既有索引须人工检查；父记录无标记时活动索引额外列出孩子。正文任意链接、证据与实际验收由 Agent 核对。
- `reparent` 支持挂接、换父或用 `null` 解除；不移动文件。写入前后检查快照，不提供跨文件事务或跨进程锁。串行编辑；中断后依据预览和已写列表回读各端，手工补齐不一致的头部，再运行 `validate` 和 `index`。不覆盖并发修改。
- 归档按主说明人工移动和修复正文链接，标注 `> 归档日期：YYYY-MM-DD`，再刷新索引。缺日期显示待核实，不用文件时间代填。
- 自定义布局加 `--custom`，递归扫描指定文档根，不强制默认路径，不写任何导航，`index` 只展示树。按仓库约定手工维护索引。跨仓混合布局先整体用 `--custom` 验证，分别按各仓约定处理导航，不在范围不全时写默认索引。
