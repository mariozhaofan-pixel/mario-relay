# 知识、身份与素材

运行 `studio/install.cmd` 后，只在本机副本填写自己的资料。下表中的路径都相对于 `studio/knowledge/`。

| 随仓库提供的样例 | 你的本地文件 | 如何使用 |
| --- | --- | --- |
| [身份设定模板](persona.example.md) | `local/persona.md` | 填公开身份、语言、语气、判断习惯和可核验的作品。已保存的工作台身份和 `profile.json` 的 `persona` 优先 |
| [知识卡样例](cards.example.json) | `local/cards.json` | 选择需要的条目结构，改写内容后重建索引 |
| [编剧模板](skills/编剧/SKILL.md) | `local/skills/编剧/SKILL.md` | 将编剧规则、交付格式和必要的附录合并到这个文件里 |
| [导演模板](skills/导演/SKILL.md) | `local/skills/导演/SKILL.md` | 放入导演规则、分镜格式、参考图要求和验收标准 |
| [素材清单](assets.example.md) | `local/assets/` | 先在本机准备素材，再通过工作台选择角色板或指定单个会话的参考目录 |

占位文字只用来展示格式。程序不会把示例知识或模板当作已提供的个人经历。密钥通过 `configure.cmd` 单独设置。不要把密码、证件号、令牌或不适合公开的联系方式写进知识卡、Skill 或人设。

## 卡片

一张卡片只描述一个可验证的事实、决定或偏好。`id` 全局唯一。`aliases` 是可命中的短语数组，`decision` 是给模型的精简结论，`evidence` 保留来源，`freshness` 记录最近确认日期。可另加 `catalog_title` 在工作台显示简短标题。`scope` 可选 `engineering`、`media`、`archive`、`style` 或 `general`。

| `audience` | 对应的配置项 | 可检索的范围 |
| --- | --- | --- |
| `SELF` | `owner_title` | 主人私聊 |
| `PRIMARY_GROUP` | `group_title` | 主群 |
| `SECONDARY_GROUP` | `secondary_group_title` | 第二个群 |
| `EXTRA_GROUP` | `extra_group_title` | 第三个群 |

在 `studio` 目录运行下面两条命令。第一条生成 `knowledge/local/knowledge.sqlite3`，第二条用自己设置的别名查看命中结果。修改卡片后重新执行第一条，重开工作台即可更新展示目录。

~~~powershell
.\.venv\Scripts\python.exe -m knowledge.rag --build
.\.venv\Scripts\python.exe -m knowledge.rag --audience SELF "你设置的别名"
~~~

## Skill 和素材

请使用 UTF-8 文件。编剧和导演是对话中的角色，例如“请用编剧身份写一段开场”“导演，把这份剧本拆成分镜”。工作台按需读取对应的本地规则和同一项目原稿。一个文件要能独立使用，外部链接和附件不会作为代码自动执行。

头像或作品参考图只在显式绑定后使用。单个群的参考图不要放到其他群的绑定目录。个人角色板独立保存在本机数据库，与群消息素材分开管理。
