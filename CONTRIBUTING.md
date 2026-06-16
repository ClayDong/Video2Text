# Contributing to Bili-Fei

感谢您对 Bili-Fei 项目的关注！以下是一些贡献指南。

## 开发环境

```bash
# 克隆仓库
git clone https://github.com/ClayDong/Video2Text.git
cd Video2Text

# 创建虚拟环境
python -m venv venv
source venv/bin/activate  # Linux/Mac
# venv\Scripts\activate   # Windows

# 安装依赖
pip install -r requirements.txt
pip install -e .          # 开发模式安装

# 本地转写额外依赖（可选）
pip install faster-whisper ctranslate2
```

## 代码规范

- **语言**：中文注释和文档，英文代码（变量名、函数名）
- **日志**：使用 `logging` 模块，不要使用 `print()`
- **异常**：使用 `bili2fei.error` 模块中的自定义异常类，禁止裸 `except:`
- **配置**：敏感信息（API Key、Token）通过 `.env` 或环境变量传入，不硬编码
- **类型注解**：函数参数和返回值请添加类型注解
- **提交信息**：使用英文，简洁描述变更意图

## 开发流程

1. Fork 本仓库
2. 创建功能分支：`git checkout -b feature/my-feature`
3. 进行修改
4. 运行测试：`pytest tests/`
5. 提交变更：`git commit -m "feat: add my new feature"`
6. 推送到远程：`git push origin feature/my-feature`
7. 创建 Pull Request

## 提交信息格式

```
<type>: <short description>

<optional body>
```

类型说明：
- `feat` — 新功能
- `fix` — 修复
- `docs` — 文档变更
- `refactor` — 重构
- `perf` — 性能优化
- `chore` — 构建/工具变更
- `ci` — CI 配置变更

## 安全注意事项

- **绝不提交** `.env`、`cookies.txt` 等含敏感信息的文件
- API Key、Token 等敏感信息请使用环境变量
- 如需提交配置示例，请使用 `.example` 后缀模板文件
- 发现安全漏洞请通过 Issues 报告

## 测试

```bash
# 运行所有测试
pytest

# 运行特定测试
pytest tests/test_config.py -v

# 带覆盖率
pytest --cov=src/bili2fei tests/
```

## 问题报告

提交 Issue 时请包含：
- 问题描述
- 复现步骤
- 预期行为与实际行为
- 环境信息（Python 版本、操作系统等）
- 相关日志或错误输出
