#!/usr/bin/env python3
"""
数据同步接收API - 服务器模块
接收本地推送的事件并存储到 Redis
"""
from flask import Flask, request, jsonify
from datetime import datetime
import json
import os
import redis
import uuid

# 配置
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", "6379"))
REDIS_DB = int(os.environ.get("REDIS_DB", "0"))
API_KEY = os.environ.get("SYNC_API_KEY", "")

app = Flask(__name__)

# Redis 连接
r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)

# Key 前缀
PREFIX = "sync"


def verify_api_key():
    """验证 API Key"""
    if not API_KEY:
        return True
    provided_key = request.headers.get("X-API-Key", "")
    return provided_key == API_KEY


def store_event(event: str, data: dict, timestamp: str) -> bool:
    """存储事件到 Redis"""
    try:
        event_id = str(uuid.uuid4())
        
        # 1. 存储事件详情
        event_key = f"{PREFIX}:events:{event_id}"
        r.hset(event_key, mapping={
            "event": event,
            "data": json.dumps(data),
            "timestamp": timestamp,
            "created_at": datetime.now().isoformat()
        })
        r.expire(event_key, 86400 * 7)  # 7天过期
        
        # 2. 更新任务状态（幂等）
        if event == "task_changed":
            task_id = data.get("task_id")
            if task_id:
                task_key = f"{PREFIX}:tasks:{task_id}"
                r.hset(task_key, mapping={
                    "status": data.get("status", ""),
                    "agent_id": data.get("agent_id", ""),
                    "updated_at": timestamp
                })
                r.expire(task_key, 86400 * 7)
        
        # 3. 更新 Agent 状态
        if event == "agent_status":
            agent_id = data.get("agent_id")
            if agent_id:
                agent_key = f"{PREFIX}:agents:{agent_id}"
                r.hset(agent_key, mapping={
                    "status": data.get("status", ""),
                    "task_name": data.get("task_name", ""),
                    "updated_at": timestamp
                })
                r.expire(agent_key, 86400 * 7)
        
        # 4. 记录最新事件索引
        r.lpush(f"{PREFIX}:latest", event_id)
        r.ltrim(f"{PREFIX}:latest", 0, 99)  # 只保留最近100条
        
        return True
    except Exception as e:
        print(f"❌ 存储事件失败: {e}")
        return False


@app.route("/api/v1/sync", methods=["POST"])
def sync_event():
    """同步事件"""
    # 验证 API Key
    if not verify_api_key():
        return jsonify({"error": "unauthorized"}), 401
    
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "invalid request"}), 400
        
        event = data.get("event")
        event_data = data.get("data", {})
        timestamp = data.get("timestamp", datetime.now().isoformat())
        
        if not event:
            return jsonify({"error": "missing event"}), 400
        
        # 检查幂等（任务状态变更）
        if event == "task_changed":
            task_id = event_data.get("task_id")
            if task_id:
                task_key = f"{PREFIX}:tasks:{task_id}"
                existing = r.hgetall(task_key)
                if existing:
                    # 状态相同，视为重复
                    if existing.get("status") == event_data.get("status"):
                        return jsonify({"status": "duplicate", "message": "ignored"}), 200
        
        # 存储事件
        if store_event(event, event_data, timestamp):
            return jsonify({"status": "ok"}), 200
        else:
            return jsonify({"error": "storage failed"}), 500
            
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/v1/tasks", methods=["GET"])
def get_tasks():
    """获取所有任务状态"""
    try:
        tasks = []
        for key in r.keys(f"{PREFIX}:tasks:*"):
            task_id = key.split(":")[-1]
            task_data = r.hgetall(key)
            task_data["task_id"] = task_id
            tasks.append(task_data)
        return jsonify(tasks)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/v1/tasks/<task_id>", methods=["GET"])
def get_task(task_id):
    """获取单个任务状态"""
    task_key = f"{PREFIX}:tasks:{task_id}"
    task_data = r.hgetall(task_key)
    if not task_data:
        return jsonify({"error": "not found"}), 404
    task_data["task_id"] = task_id
    return jsonify(task_data)


@app.route("/api/v1/agents", methods=["GET"])
def get_agents():
    """获取所有 Agent 状态"""
    try:
        agents = []
        for key in r.keys(f"{PREFIX}:agents:*"):
            agent_id = key.split(":")[-1]
            agent_data = r.hgetall(key)
            agent_data["agent_id"] = agent_id
            agents.append(agent_data)
        return jsonify(agents)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/v1/agents/<agent_id>", methods=["GET"])
def get_agent(agent_id):
    """获取单个 Agent 状态"""
    agent_key = f"{PREFIX}:agents:{agent_id}"
    agent_data = r.hgetall(agent_key)
    if not agent_data:
        return jsonify({"error": "not found"}), 404
    agent_data["agent_id"] = agent_id
    return jsonify(agent_data)


@app.route("/health", methods=["GET"])
def health():
    """健康检查"""
    try:
        r.ping()
        return jsonify({"status": "ok", "redis": "connected"})
    except Exception as e:
        return jsonify({"status": "error", "redis": str(e)}), 500


if __name__ == "__main__":
    print("=" * 50)
    print("数据同步接收API")
    print(f"Redis: {REDIS_HOST}:{REDIS_PORT}")
    print(f"监听: http://0.0.0.0:18792")
    print("=" * 50)
    app.run(host="0.0.0.0", port=8001, debug=False)
