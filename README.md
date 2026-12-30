# Peach 多标签与片段定位

街道和公园都出现在同一部骑行短片里。骑手戴着眼镜经过公园的是哪几秒？这个独立工具可以用已有的标签和时间记录，分别查找符合条件的整部视频和标签同时出现的片段。

本项目与 Peach 官方无隶属关系，未接入 Peach 生产库。它不读取视频、不扫描媒体目录、不运行视觉模型。示例中的短片、分镜、标签和 `ai` 来源均为虚构。

## 快速开始

### 打开离线演示

1. 在 GitHub 仓库首页选择 **Code → Download ZIP**，完整解压源码包。
2. 打开解压后含 `multitag.py` 的目录，双击 **`index.html`**，点「打开离线演示」。也可直接打开 `demo/index.html`。浏览器需启用 JavaScript，无需 Python、服务器或网络连接。
3. 保持「全部符合」，点击「公园 ＋ 眼镜」，切换到「同段」。结果应为 **30–42 秒**。再试「街道 ＋ 公园」，同片找到 1 部，同段为 0 部。

网页模拟三部短片，刷新就会重置。它与命令行共享骑行示例的四个初始生效标签和时间。两边的建议词、来源、批号与重放规则各自独立，不会互相保存修改。更多操作见[演示说明](demo/README.md)。

### 在命令行验证

在同一目录打开终端，使用 Python 3.10 或更高版本。只需标准库，无需安装依赖、联网或使用 GPU。Windows 上可用 `py -3` 替换 `python`，其他平台可用 `python3`。

```text
python -I -B -S multitag.py demo
```

最后一行应为 `PASS | synthetic evidence only | 5 queries + rejection + replay + undo`。演示只在内存中运行。如果预期结果不一致，程序以非零状态退出。

例片 `ride-01` 有 60 秒。骑行贯穿全片，街道在前 26 秒，公园从第 30 秒开始，眼镜出现在第 12 到 42 秒。下面的结束时间都不包含在结果中。

| 查询 | 匹配结果 |
| --- | --- |
| 同片有街道和公园 | ride-01 |
| 同段有街道和公园 | 无 |
| 同段有骑行、眼镜和街道 | 12 至 26 秒 |
| 同段有骑行、眼镜和公园 | 30 至 42 秒 |
| 同片有晴天 | 无，仅有建议记录 |

## 如何选择输出

| 命令 | 内容 | 用途 |
| --- | --- | --- |
| effective | 当前全量快照，含直接叶级词、时段和来源 | 给适配器读取，尚未验证 Peach 原生导入 |
| show | 父词、建议、拒绝、冲突和分段裁决 | 本地复核 |
| export | 活动证据 JSONL，可含已被拒绝覆盖的旧 accepted 行 | 本地逐条追查，不能按 accepted 过滤后导入 |
| export STATE --history | 含已撤回批的证据和撤回标记，缺少词表 | 私有审计，不能直接导入或用于完整恢复 |
| backup | 全量档案，含词表和已撤回历史 | 私有备份，不可直接导入或公开 |

effective 输出全量生效快照，不提供增量或删除授权。缺行或空数组都不能解释为要求清除原生标签或其他来源的记录。可用 [初始结果](examples/expected-ride.json) 和 [纠正撤回后的结果](examples/expected-effective.json) 核对解析。它们均为预先写好的虚构预期值。字段定义见 FORMAT.md。

## 复现两份接入快照

请在新的可写目录解压运行。每次试验使用新的档案名和输出名，避免复用旧结果。以下步骤只使用随包提供的虚构数据。写入新快照及备份需要支持硬链接的本地文件系统。

```text
python -I -B -S multitag.py ingest demo.json examples/ride.jsonl
python -I -B -S multitag.py effective demo.json --out initial.json
python -I -B -S multitag.py find demo.json asset 街道 公园
python -I -B -S multitag.py find demo.json overlap 骑车 眼镜 公园
python -I -B -S multitag.py ingest demo.json examples/manual.jsonl
python -I -B -S multitag.py ingest demo.json examples/correction.jsonl
python -I -B -S multitag.py ingest demo.json examples/replay.jsonl
python -I -B -S multitag.py effective demo.json
python -I -B -S multitag.py undo demo.json ride-sample
python -I -B -S multitag.py ingest demo.json examples/ride.jsonl
python -I -B -S multitag.py effective demo.json --out current.json
python -I -B -S multitag.py backup demo.json private-backup.json
python -I -B -S multitag.py show private-backup.json
```

1. 将 initial.json 作为 JSON 对象与 examples/expected-ride.json 比较。应有骑行、眼镜、公园和街道。父项活动、建议晴天都不会进入快照。
2. 人工拒绝眼镜后，另一批重放它的别名，第八条命令的输出只保留骑行、公园和街道。即使原始 accepted 证据仍在，眼镜也不会出现。
3. 撤回 ride-sample 后重放原批，返回 changed 为 false。current.json 应等于 examples/expected-effective.json。骑车和骑行合并，剩下人工的 [0,25000) 与 [30000,60000) 毫秒两段。街道仅有 manual 整片支持，segments 为空。
4. 请仅将 current.json 交给适配器。private-backup.json 可完整恢复当前档案，包含已拒绝和撤回的私有历史。真实数据需要另做脱敏，切勿分享备份或原始档案。

测试程序自动比较两份预期结果的 JSON 内容，不依赖缩进或键的顺序。

## 在新目录恢复并复查

沿用上面的虚构结果，在当前目录执行以下命令。restore 目录应事先不存在。这些命令只向新文件写入，保留原档案和唯一备份。

```text
python -I -B -S -c "from pathlib import Path; Path('restore').mkdir()"
python -I -B -S multitag.py backup private-backup.json restore/fresh.json
python -I -B -S multitag.py ingest restore/fresh.json examples/ride.jsonl
python -I -B -S multitag.py ingest restore/fresh.json examples/replay.jsonl
python -I -B -S multitag.py effective restore/fresh.json
python -I -B -S multitag.py export restore/fresh.json --history
```

恢复使用原档案格式。两次重放均应显示 changed 为 false。生效快照仍应等于 examples/expected-effective.json。仅在虚构示例中查看最后一条命令的输出，其中 11 条历史证据包含 5 条 withdrawn 为 true 的记录。去掉 --history 则只有 6 条活动批证据。它们仍包括眼镜的接受与拒绝记录，不能直接当成标签。

## 用自己的合成数据试验

复制并编辑 examples 下的词表和证据文件。创建新档案时，可用 `python -I -B -S multitag.py ingest sample.json sample.jsonl --vocab terms.json` 指定词表。后续导入直接使用档案中的词表。字段、时间、冲突规则、输出和恢复操作见 FORMAT.md。只有显式指定档案的写命令会保存状态。档案为明文，请妥善保管。

## 运行自动测试

```text
python -I -B -S test_multitag.py
```

测试会在源码目录内创建并清理临时子目录，需有写入权限。每次 CLI 调用都是独立进程。预期 22 项全部通过。设计范围为小型本地档案，每次操作会读取整个档案，变更时重写整个文件。这里的增量指按批追加、去重和撤回。

## 隐私和许可

网页和 CLI 可离线使用，不上传数据。档案和备份是明文，含拒绝及撤回历史。生效快照仍可能带有私人词条和资产 ID。请将自己的档案、词表、导出及备份保存在仓库之外，分享前逐项脱敏。

Copyright (c) 2026 Edward4226。工具、文档、测试、虚构样例和离线演示采用 [MIT 许可证](LICENSE)。详见[来源说明](NOTICE.md)和[贡献指南](CONTRIBUTING.md)。
