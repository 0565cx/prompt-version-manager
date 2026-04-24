---
name: prompt-version-manager
description: 管理提示词修订与版本追踪，支持自动保存、手动保存、版本号自动生成与自定义覆盖，并生成可视化差异标注（HTML/终端）。Use when the user mentions 提示词修改、版本管理、diff 对比、自动保存、手动保存、版本号、修订记录.
---

# Prompt Version Manager

## 适用场景

当用户希望在提示词迭代过程中做到以下任一目标时使用本技能：

- 可追踪每次修改并保留历史版本
- 支持自动保存（监听文件变化）与手动保存
- 根据修改次数自动生成版本号
- 支持手动指定或修改版本号
- 生成可视化差异标注（HTML 或终端）

## 快速开始

1. 在工作目录初始化仓库：

```bash
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py init
```

2. 手动保存一个版本：

```bash
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py save --file prompt.txt --mode manual --note "first draft"
```

3. 启动自动保存（监听文件变化）：

```bash
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py autosave --file prompt.txt --interval 2
```

4. 生成可视化差异（HTML）：

```bash
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py diff --from v1.0.1 --to v1.0.3 --format html
```

5. 打开交互式网页界面（调用后自动弹出）：

```bash
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py ui
```

默认会启动本地服务并自动打开浏览器，终端保持运行；完成后 `Ctrl+C` 退出。

## 工作流

### 1) 初始化

- 默认在当前目录创建 `.prompt_versions/`
- 存储版本快照、元数据、版本索引、diff 输出

### 2) 保存策略

- **手动保存**：用户明确触发 `save`
- **自动保存**：`autosave` 监听目标文件内容变化后自动触发保存
- 内容未变化时不生成新版本

### 3) 版本号规则

- 默认格式：`v<major>.<minor>.<revision_count>`
- `revision_count` 为累计有效保存次数（即“修改次数”）
- 可通过 `save --version vX.Y.Z` 覆盖自动版本号

### 4) 差异可视化

- `diff --format html` 生成左右对照高亮文件（新增/删除/替换）
- `diff --format ansi` 在终端输出带颜色的逐行差异
- `ui` 启动网页界面，默认对比两个版本；点击“+ 第三个版本”可扩展为三版本同时对比，且对照基准始终是最左侧版本
- `ui` 面板标题显示你输入的版本号（不使用 A/B/C 固定文案）
- `ui` 页面仅保存右侧新版提示词；保存时要求填写“保存地址”和“版本名称”，并写入 `.prompt_versions` 正式索引

## 常用命令

```bash
# 初始化
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py init

# 手动保存（自动版本号）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py save --file prompt.txt --mode manual --note "rewrite constraints"

# 手动保存（自定义版本号）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py save --file prompt.txt --mode manual --version v1.1.0 --note "milestone"

# 手动保存（自定义版本号，并把后续自动版本的主/次版本基线同步为 X.Y）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py save --file prompt.txt --mode manual --version v2.0.0 --adopt-baseline --note "milestone"

# 仅调整后续自动版本号的主/次段（第三段仍随累计保存次数递增）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py meta-set --major 2 --minor 1

# 自动保存（监听）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py autosave --file prompt.txt --interval 2

# 打开网页界面（会自动在浏览器打开）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py ui

# 指定端口启动网页界面（不自动打开浏览器）
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py ui --port 8766 --no-open

# 列出版本
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py list

# 生成差异报告
python3 ~/.cursor/skills/prompt-version-manager/scripts/prompt_version_manager.py diff --from v1.0.2 --to v1.0.5 --format html
```

## 结果交付约定

执行完版本操作后，返回以下信息给用户：

- 最新版本号、保存模式（auto/manual）、时间戳、备注
- 若生成 diff：输出文件路径（HTML）或终端摘要（ANSI）
- 失败时给出可执行的修复建议（文件不存在、版本号冲突等）

## 额外参考

- 更多字段与目录细节见 [reference.md](reference.md)
