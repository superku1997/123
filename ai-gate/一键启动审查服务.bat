@echo off
chcp 65001 >nul
cd /d %~dp0

if not exist .env (
    copy .env.example .env >nul
    echo 已根据 .env.example 生成 .env，请填入 LLM_API_KEY 后重新运行
)

python -c "import flask,requests" 2>nul
if errorlevel 1 (
    echo 缺少依赖，正在安装...
    python -m pip install -r requirements.txt
)

echo 启动 AI 代码审查闸门...
python app.py
pause
