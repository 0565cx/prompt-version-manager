# Prompt Version Manager Reference

## 存储结构

默认根目录：`.prompt_versions/`

- `meta.json`: 全局信息（计数器、基线版本、最后更新时间）
- `index.json`: 版本列表（按时间顺序）
- `snapshots/<version>.txt`: 每个版本的提示词快照
- `diffs/<from>__<to>.html`: HTML 差异文件
- UI 通过你填写的“保存地址”直接写入目标提示词文件，再纳入版本索引

## 元数据说明

`meta.json` 关键字段：

- `major`: 主版本号，默认 `1`
- `minor`: 次版本号，默认 `0`
- `revision_count`: 有效保存次数（自动版本号依据）
- `last_version`: 最近一次版本号

`index.json` 每条记录字段：

- `version`: 版本号
- `mode`: `auto` 或 `manual`
- `source_file`: 源文件绝对路径
- `snapshot_file`: 快照路径
- `note`: 备注
- `timestamp`: ISO 时间
- `change_lines`: 相比上个版本的行级变更量（added + removed）
- `hash`: 当前内容 sha256

## 自动版本号规则

默认生成：

`v{major}.{minor}.{revision_count}`

当用户不传 `--version` 时，保存会先将 `revision_count + 1`，再按上式生成版本号。

## 自定义版本号规则

- 使用 `save --version vX.Y.Z` 覆盖自动版本号
- 若版本号已存在会报错，避免覆盖历史
- 默认情况下自定义版本号不会改写 `meta.major/minor`；若希望后续自动版本继承新的主/次基线，可在保存时加 `--adopt-baseline`（要求版本号匹配 `vX.Y.Z`）
- 也可用 `meta-set --major/--minor` 单独调整基线

## 推荐实践

- 重大改写时使用手动保存 + `--note`
- 日常微调时开启 `autosave`
- 发布前生成一次里程碑版本（例如 `v2.0.0`）并输出 HTML diff 归档
- 偏好可视化编辑时，直接运行 `ui` 子命令在浏览器中左右输入并对比

## UI 服务模式

- `ui` 会启动本地 HTTP 服务（默认 `127.0.0.1:8765`）并自动打开浏览器
- 页面默认双版本对比，可通过“+ 第三个版本”切换到三版本对比；比较基准固定为最左侧版本
- 对比栏标题直接显示你填写的版本号
- 仅支持保存右侧输入框内容为正式版本（进入 `index.json` 与 `snapshots/`）
- 保存时需提供“保存地址”和“版本名称”
- 输入框默认大尺寸并可滚动，适合几千字提示词编辑与比对
