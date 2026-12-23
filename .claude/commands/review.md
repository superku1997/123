---
description: 按本仓库审查标准，对指定提交区间做一次只读审查
argument-hint: <base> <head>，例如 19256a8 e77ff7b（留空则用 19256a8..e77ff7b）
allowed-tools: Bash(git log:*), Bash(git diff:*), Bash(git show:*), Read, Grep, Glob
---

按根目录 `CLAUDE.md` 的审查标准执行，不要重复询问步骤，也不要修改任何文件。

审查区间：`${1:-19256a8}..${2:-e77ff7b}`

执行要求：
1. `git log --oneline ${1:-19256a8}..${2:-e77ff7b}` 展示提交
2. `git diff ${1:-19256a8} ${2:-e77ff7b} -- ai-gate/demo-app` 取变更
3. 读取 `ai-gate/cases/pay_gate_cases.csv` 中启用的用例
4. 以变更后的代码为准逐条判定 pass/fail/skip，每条给出文件+函数依据
5. 按 CLAUDE.md 第四节定风险等级、第五节定放行结论
6. 严格用 CLAUDE.md 第七节的输出格式作答
