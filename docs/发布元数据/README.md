# 发布元数据（`jishi-release-meta`，格式版本 1）

> M376 / 新官网 G9：每个正式版一份稳定 JSON，供文档站消费与脚本校验。
> 生成器：`tools/release_meta.py`（**别手改 JSON**；改 CHANGELOG / 示例 / 标准库后重跑）。

## 怎么生成 / 校验

```bash
python tools/release_meta.py                 # 最新正式版 → docs/发布元数据/<版本>.json
python tools/release_meta.py --版本 0.4.1    # 指定版本
python tools/release_meta.py --check         # 目录下所有 JSON 与源码 / CHANGELOG / 示例一致
```

## 字段

| 字段 | 说明 |
|---|---|
| `格式` / `格式版本` | 固定 `"jishi-release-meta"` / `1` |
| `版本` | 语义化版本（取 `CHANGELOG.md` 的 `## [x.y.z] - YYYY-MM-DD`） |
| `日期` | 该版发布日期 |
| `一句话` | 版本标题括号里的「主菜：…」（去 markdown 粗体）；没有则取正文首段 |
| `变更摘要` | 该版正文里的 `###` 小节标题（按出现顺序） |
| `示例清单` | `tools/docs_examples.py` 收集的所有可运行示例：`来源` / `名称` / `类型` / `哈希`（`sha256:` + 归一代码哈希） |
| `示例数` | `len(示例清单)` |
| `契约哈希` | `sha256:` + SHA-256（紧凑有序 JSON：`{"语言规格": 语言规格去 content_hash, "示例清单": [{来源,名称,哈希}]}`） |

## 口径

- 示例清单与 `tools/check_docs_examples.py` 同源：语言卡、`examples/ai/few-shot.md`、
  教程各章可运行单元（跳过段不进清单）；改动示例文本会改变对应 `哈希` 与 `契约哈希`。
- 契约哈希反映「这一版的文档 / 示例对应哪套语言契约」；文档站可与 `jishi --lang-spec`
  的 `content_hash` 一起做缓存失效与一致性校验。
