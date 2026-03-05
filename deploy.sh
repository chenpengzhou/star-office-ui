#!/bin/bash
# Star-Office-UI 部署脚本
# 在 ECS 服务器上运行

echo "========== Star-Office-UI 部署 =========="

# 1. 创建目录
mkdir -p /app/star-office-ui
cd /app/star-office-ui

# 2. 解压（如果有上传的压缩包）
if [ -f "../star-office-ui.tar.gz" ]; then
    tar -xzf ../star-office-ui.tar.gz
    echo "✅ 解压完成"
fi

# 3. 安装依赖
cd backend
pip3 install flask -q

# 4. 启动服务
cd /app/star-office-ui/backend
nohup python3 app.py > /app/star-office-ui.log 2>&1 &

echo "========== 部署完成 =========="
echo "访问地址: http://8.141.101.6:18791"
