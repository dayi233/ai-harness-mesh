# 数据库迁移与还原 · Database recovery

## 先明确恢复范围

数据库包含本机原始对话、路径、成员、任务、授权记录和原生会话标识。请把副本放在仅自己可访问的本地目录。备份文件未加密。不要随反馈或源码外发。

`db-backup` 使用 SQLite 在线备份，包含已提交的 WAL 数据。活动事务尚未提交的改动不进入该次快照。备份不会复制外部附件、项目文件、Git 工作树、宿主配置、登录状态或原生会话。完整迁移时需分别保留这些内容。跨机器或移动目录后，请重新核对绝对路径和授权。

## Windows 演练

1. 使用新版程序执行以下命令前，先确认目标数据库路径。当前默认路径为 `~/.ai-harness-bridge/bridge.db`。使用自定义数据库时修改 `$source`。若要备份整个用户目录，先退出旧控制台和相关监听器。
2. 在完整解压后的 Windows 包目录打开 PowerShell。以下示例生成独立目录和新文件，避免改动现有数据库。

```powershell
$source = Join-Path $HOME '.ai-harness-bridge/bridge.db'
$folder = Join-Path $HOME ('Mesh-private-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
$copy = Join-Path $folder 'snapshot.db'
$test = Join-Path $folder 'restored.db'
$info = & .\AI-Harness-Mesh.exe --cli --db $source db-info | ConvertFrom-Json
if (!$info.ok) { throw $info.error }
$info.counts
$saved = & .\AI-Harness-Mesh.exe --cli --db $source db-backup $copy | ConvertFrom-Json
if (!$saved.ok) { throw $saved.error }
$saved.sha256
$restored = & .\AI-Harness-Mesh.exe --cli db-restore $copy $test --sha256 $saved.sha256 | ConvertFrom-Json
if (!$restored.ok -or $restored.sha256 -ne $saved.sha256) { throw '还原校验未通过' }
& .\AI-Harness-Mesh.exe --cli --db $test db-info | ConvertFrom-Json
```

3. 对照 **备份时** 的 `counts`、摘要和完整性结果。如果备份期间仍有新消息，首次检查的计数可能不同。快照只作保留，演练或升级使用还原副本。
4. `db-info`、`db-backup`、`db-restore` 不启动工作线程。首次由普通 Mesh 功能打开旧库时，程序会在事务中应用新增表并写入版本记录。未带版本记录的旧库显示修订号 0，1.8.x 为 1，2.0.0 为 2。不能识别的将来版本会被拒绝。离线导出脱敏诊断包可执行 `.\AI-Harness-Mesh.exe --cli diagnostics --out bundle.zip`（源码版 `python bridge_cli.py diagnostics --out bundle.zip`）；零计费协议与适配器自测可执行 `.\AI-Harness-Mesh.exe --cli adapter-selftest`（源码版 `python bridge_cli.py adapter-selftest`）。
5. 确认旧实例和自动监听器均已停止，先检查原生会话是否仍在处理。还原的旧队列可能包含后来已经完成的工作。核对待处理项、目录授权和绑定后，再决定是否在专用配置中启用副本。避免两套配置同时使用同一份任务、工作树或宿主会话。

## 源码命令与回退

```text
python bridge_cli.py --db OLD.db db-info
python bridge_cli.py --db OLD.db db-backup SNAPSHOT.db
python bridge_cli.py db-restore SNAPSHOT.db NEW.db --sha256 DIGEST_FROM_BACKUP
python bridge_cli.py --db NEW.db db-info
```

目标文件及同名 SQLite 辅助文件已存在时，命令会停止。不要删除正在使用的 WAL 或 SHM 文件，也不要直接复制运行中数据库的主文件。若校验不符，保留原始文件，使用其他新文件名重新备份。

回退时停止新版本，使用升级前保留的原始副本及相同版本、配置和外部文件。请勿让旧版直接修改已经升级的数据库。新版本运行期间产生的记录不会自动合并回旧版。独立演练可运行 `python tests/check_upgrade.py OLD_SOURCE_ROOT`。这会执行所指定目录中的旧代码，请只指向可信的源码副本。

## English summary

Use the commands above to inspect an existing database, make a consistent online backup, restore with the reported digest and inspect the restored copy. Replace the example names with paths in an existing private directory. Backups are unencrypted and include private messages and authorizations. Keep attachments, projects, native sessions and client settings separately.

Restoring creates a new inactive file. Existing targets and associated SQLite sidecars are refused. Only normal Mesh startup migrates a legacy schema. Review old queues, session bindings, paths and active client work before enabling that copy. For rollback, stop the new instance and use a pre-upgrade backup with the matching older program and external files. Changes made after that backup require separate reconciliation.
