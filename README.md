# 智能家庭理财系统

这是一个面向家庭共同记账与预算管理场景的 Web 系统，目标是让家庭成员可以一起记账、一起看预算、一起看财务状况，并通过报表和 AI 辅助更快理解家庭资金变化。

当前项目已经完成核心 MVP，并进入“功能增强 + 产品化打磨”阶段。现在系统不仅支持基础记账、预算、报表、导入导出，也已经接入真实 AI 能力，支持自然语言分析与受权限限制的部分增删改查。

## 当前已完成功能

- 用户注册与登录
- 家庭创建与成员加入
- 收入管理
- 支出管理
- 账户管理
- 分类管理
- 月度总预算
- 分类预算
- 首页财务看板
- 报表分析
- Excel / CSV 导入导出
- 月度 Excel / PDF 财务报告
- 悬浮式 AI 财务助手

## AI 功能现状

当前 AI 已接入 `deepseek-v4-flash`，不是单纯提示词演示。

已支持：

- AI 消费分析
- AI 预算建议
- 异常消费识别
- 家庭财务健康评分
- 月度智能总结
- 自然语言问答
- 自然语言驱动的部分增删改查

当前 AI 可操作对象：

- 收入
- 支出
- 预算
- 分类

权限规则：

- 普通成员：仅可操作自己的收入、支出
- 管理员：可操作全家的收入、支出、预算、分类

## 主要页面

- `/` 首页看板
- `/income/` 收入管理
- `/expense/` 支出管理
- `/reports/` 报表分析
- `/import-export/` 数据导入导出
- `/settings/` 设置中心

## 技术栈

- 后端：Django 4.2
- 数据库：SQLite
- 前端：Bootstrap 5
- 图表：ECharts
- Excel：openpyxl
- PDF：reportlab
- AI：DeepSeek API（通过 OpenAI SDK 兼容方式调用）

## 运行环境

- Python 3.10+
- Windows PowerShell

## 安装依赖

```powershell
pip install -r requirements.txt
```

## 初始化数据库

```powershell
python manage.py migrate
```

## AI 配置

项目根目录下新增 `.env` 文件，至少配置以下内容：

```env
DEEPSEEK_API_KEY=你的DeepSeek密钥
DEEPSEEK_API_BASE=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
```

说明：

- `DEEPSEEK_API_KEY` 未配置时，AI 功能不会正常调用大模型
- 当前默认模型为 `deepseek-v4-flash`

## 启动项目

项目默认端口为 `8001`：

```powershell
python manage.py runserver 8001
```

启动后访问：

[http://127.0.0.1:8001/](http://127.0.0.1:8001/)

## 首次使用建议流程

1. 注册账号并登录
2. 创建家庭账本
3. 在设置中心补充成员、账户、分类、预算
4. 在收入和支出页面录入账单
5. 在首页查看家庭财务总览
6. 在报表页查看趋势和预算执行
7. 通过悬浮 AI 助手进行分析、问答或辅助录入

## 已知产品特性

- 支出录入中的“是否公共”已支持正常勾选
- AI 分类新增支持自动识别“收入分类 / 支出分类”
- 普通成员进入受限页面时会自动拦截

## 后续计划

- AI 结果存档与多轮记忆
- 年度报表
- 更完整的导入失败提示
- 家庭邀请加入流程
- 更细致的页面交互优化

## 文档说明

- 当前开发进度请查看 [项目进度.md](/D:/BIYE/WLY/项目进度.md)
- 详细方案请查看 [智能家庭理财系统设计方案.md](/D:/BIYE/WLY/智能家庭理财系统设计方案.md)
