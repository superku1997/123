#!/bin/sh
# 容器入口：把挂载进来的 Deploy Key 复制成权限正确的私钥，写好 ssh config，再交给 gunicorn。
# 直接在任意目录挂载私钥时权限往往是 644，ssh 会拒绝使用（UNPROTECTED PRIVATE KEY FILE），
# 所以先复制到 /root/.ssh 并 chmod 600。
# 同时写 /root/.ssh/config：GIT_SSH_COMMAND 只对 entrypoint 派生的进程链生效，
# docker exec 进去的新 shell 拿不到，写成 config 才能让容器内任何 git/ssh 调用都用上这把 key。
set -e

if [ -f "$GIT_DEPLOY_KEY" ]; then
    mkdir -p /root/.ssh
    chmod 700 /root/.ssh
    cp "$GIT_DEPLOY_KEY" /root/.ssh/id_deploy
    chmod 600 /root/.ssh/id_deploy

    cat > /root/.ssh/config <<'SSHCONFIG'
Host github.com
    IdentityFile /root/.ssh/id_deploy
    IdentitiesOnly yes
    StrictHostKeyChecking yes

Host *
    IdentityFile /root/.ssh/id_deploy
    IdentitiesOnly yes
SSHCONFIG
    chmod 600 /root/.ssh/config

    export GIT_SSH_COMMAND="ssh -i /root/.ssh/id_deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
    echo "[entrypoint] Deploy Key 已就绪，git 将使用 SSH 克隆"
else
    echo "[entrypoint] 未挂载 Deploy Key（$GIT_DEPLOY_KEY 不存在），只有公开仓库能克隆"
fi

exec "$@"
