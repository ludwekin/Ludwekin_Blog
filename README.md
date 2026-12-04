# Ludwekin Blog

基于 [Fuwari](https://github.com/saicaca/fuwari) 深度定制的个人博客（Astro 5 + Svelte 5 + Tailwind CSS）。

- 在线地址：https://7771212.xyz
- 模板来源：https://github.com/Besty0728/fuwari （MIT）
- 部署方式：本地 `pnpm build` → 打包 `dist/` → 上传到新加坡服务器（43.163.117.238），由 nginx 提供静态服务

## 写文章

```bash
pnpm run new-post -- "文章标题"
```

在 `src/content/posts/` 生成的 Markdown 中填写 front matter：

```yaml
---
title: 文章标题
published: 2026-01-01T10:00:00
description: 摘要
image: /images/cover.jpg
tags: [标签1, 标签2]
category: 分类
draft: false
---
```

图片放到 `public/images/`。更多格式见 `BLOG_GUIDE.md`。

## 本地预览

```bash
pnpm install
pnpm dev      # http://localhost:4321
pnpm build    # 产出 dist/
```

## 目录结构

| 路径 | 说明 |
| :--- | :--- |
| `src/config.ts` | 站点信息、导航、个人资料、主题色、背景图 |
| `src/content/posts/` | 文章 Markdown |
| `src/content/works/` | 作品集 Markdown |
| `src/content/friends/` | 友链数据（JSON） |
| `src/content/spec/` | 关于 / 友链等页面文案 |
| `src/components/widget/` | 侧栏小组件（个人资料、标签、访客信息等） |
| `public/` | 静态资源（图片、favicon 等） |

## 动态功能后端

访客统计、文章浏览量、评论、服务器状态等动态能力由 `backend/metrics_daemon.py` 提供：

- 监听 `127.0.0.1:8090`，由 nginx 将 `/api/` 反向代理到该端口
- 使用 Python 标准库，无需额外依赖
- 运行态数据保存在 `site-state.json`（访客、浏览量、评论）
- systemd 示例见 `backend/personal-metrics.service`
- 前端相关文件：`src/components/widget/VisitorInfo.astro`、`src/components/widget/Profile.astro`、`src/components/CommentSection.astro`、`src/pages/status.astro`

## 常用命令

```bash
pnpm run new-post -- "标题"   # 新建文章
pnpm run dev                  # 本地开发
pnpm run build                # 构建
pnpm run format               # 格式化（Biome）
pnpm run lint                 # 检查并修复
```
