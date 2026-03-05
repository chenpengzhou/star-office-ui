#!/usr/bin/env python3
"""
塔罗会 - 改造版后端
接入调度系统数据库，实时显示 Agent 任务状态
支持多龙虾访客系统、Join Key 机制升级、并发控制
"""
from flask import Flask, jsonify, send_from_directory, make_response, request
from datetime import datetime, timedelta
import json
import os
import sqlite3
import threading
import uuid
import time

# 调度系统数据库 - 支持环境变量配置
SCHEDULER_DB = os.environ.get("SCHEDULER_DB", "/home/robin/.openclaw/data/scheduler.db")

# Redis 配置 - 用于访客会话持久化
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", "6379"))
REDIS_DB = int(os.environ.get("REDIS_DB", "0"))

# 尝试导入 Redis
try:
    import redis
    _redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
    _redis_client.ping()
    _USE_REDIS = True
    print(f"✅ Redis 连接成功: {REDIS_HOST}:{REDIS_PORT}")
except Exception as e:
    _redis_client = None
    _USE_REDIS = False
    print(f"⚠️ Redis 连接失败，使用内存存储: {e}")

# 本地状态文件
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
# frontend 在项目根目录，不在 backend 下
FRONTEND_DIR = os.path.join(os.path.dirname(ROOT_DIR), "frontend")
STATE_FILE = os.path.join(ROOT_DIR, "state.json")
AGENTS_STATE_FILE = os.path.join(ROOT_DIR, "agents-state.json")
JOIN_KEYS_FILE = os.path.join(ROOT_DIR, "join-keys.json")

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="/static")

# Agent 名称映射
AGENT_NAMES = {
    "product-manager": "产品-埃姆林",
    "architect": "架构-莎伦",
    "dev-engineer": "开发-阿尔杰",
    "qa-tester": "质量-伦纳德",
    "sre-engineer": "运维-嘉德丽雅"
}

# 任务状态 -> UI 状态映射
STATUS_TO_UI = {
    "待处理": "writing",
    "处理中": "executing", 
    "待审核": "researching",
    "审核通过": "idle",
    "审核不通过": "error",
    "已完成": "idle",
    "已验收": "idle"
}

# 步骤 -> 区域
STEP_TO_AREA = {
    "产品方案": "writing",
    "技术方案": "writing",
    "开发": "writing",
    "代码审核": "researching",
    "测试": "executing",
    "部署": "executing"
}

join_lock = threading.Lock()
VERSION_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")

# 访客会话存储
# 支持 Redis 持久化或内存存储
GUEST_KEY_PREFIX = "staroffice:guests:"

def _get_guest(session_id):
    """从存储获取访客"""
    if _USE_REDIS and _redis_client:
        data = _redis_client.get(f"{GUEST_KEY_PREFIX}{session_id}")
        return json.loads(data) if data else None
    return guest_sessions.get(session_id)

def _set_guest(session_id, guest):
    """存储访客"""
    if _USE_REDIS and _redis_client:
        _redis_client.set(f"{GUEST_KEY_PREFIX}{session_id}", json.dumps(guest), ex=3600)  # 1小时过期
    guest_sessions[session_id] = guest

def _del_guest(session_id):
    """删除访客"""
    if _USE_REDIS and _redis_client:
        _redis_client.delete(f"{GUEST_KEY_PREFIX}{session_id}")
    guest_sessions.pop(session_id, None)

def _get_all_guests():
    """获取所有访客"""
    if _USE_REDIS and _redis_client:
        guests = []
        for key in _redis_client.keys(f"{GUEST_KEY_PREFIX}*"):
            data = _redis_client.get(key)
            if data:
                guests.append(json.loads(data))
        return guests
    return list(guest_sessions.values())

def _count_guests_by_key(key):
    """统计指定 key 的访客数"""
    if _USE_REDIS and _redis_client:
        count = 0
        for k in _redis_client.keys(f"{GUEST_KEY_PREFIX}*"):
            data = _redis_client.get(k)
            if data:
                guest = json.loads(data)
                if guest.get("key") == key:
                    count += 1
        return count
    return sum(1 for g in guest_sessions.values() if g.get("key") == key)

# 内存备份（Redis 不可用时使用）
guest_sessions = {}

# 状态 -> 区域映射
STATUS_TO_AREA = {
    "idle": "breakroom",
    "writing": "writing",
    "researching": "writing",
    "executing": "writing",
    "syncing": "writing",
    "error": "error"
}


def get_scheduler_tasks():
    """从调度系统获取任务状态"""
    tasks = []
    try:
        conn = sqlite3.connect(SCHEDULER_DB)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, name, step, status, feedback, notify_count, agent_id, updated_at 
            FROM tasks 
            ORDER BY updated_at DESC
            LIMIT 20
        """)
        rows = cursor.fetchall()
        conn.close()
        
        for row in rows:
            tasks.append({
                "id": row[0],
                "name": row[1],
                "step": row[2],
                "status": row[3],
                "feedback": row[4],
                "notify_count": row[5],
                "agent_id": row[6],
                "updated_at": row[7]
            })
    except Exception as e:
        print(f"读取调度数据库失败: {e}")
    
    return tasks


def get_agent_status_from_scheduler():
    """从Redis获取Agent实时状态（完全从心跳读取）"""
    import redis
    import json
    try:
        r = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)
        heartbeat_data = {}
        for key in r.keys("sync:agents:*"):
            agent_id = key.split(":")[-1]
            heartbeat_data[agent_id] = json.dumps(r.hgetall(key))
    except Exception as e:
        print(f"Redis连接失败: {e}")
        heartbeat_data = {}
    
    agents = []
    
    for agent_key, agent_name in AGENT_NAMES.items():
        # 从Redis获取Agent心跳状态
        hb = heartbeat_data.get(agent_key)
        
        if hb:
            hb_info = json.loads(hb)
            agent_status = hb_info.get("status", "offline")
            current_task = hb_info.get("current_task")
            last_heartbeat = hb_info.get("last_heartbeat", "")
            
            # 根据心跳状态确定UI状态
            if agent_status == "busy":
                ui_state = "executing"
                detail = current_task if current_task else "工作中..."
                area = "writing"
            elif agent_status == "online":
                ui_state = "idle"
                detail = "等待任务中..."
                area = "breakroom"
            else:  # offline
                ui_state = "idle"
                detail = "离线..."
                area = "breakroom"
        else:
            ui_state = "idle"
            detail = "等待任务中..."
            last_heartbeat = datetime.now().isoformat()
            area = "breakroom"
        
        agents.append({
            "agentId": agent_key,
            "name": agent_name,
            "isMain": False,
            "state": ui_state,
            "detail": detail,
            "updated_at": last_heartbeat,
            "area": area,
            "source": "scheduler",
            "task": None
        })
    
    return agents


# ============== 原有代码保留 ==============

@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


DEFAULT_STATE = {
    "state": "idle",
    "detail": "等待任务中...",
    "progress": 0,
    "updated_at": datetime.now().isoformat()
}


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = None

    if not isinstance(state, dict):
        state = dict(DEFAULT_STATE)
    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


if not os.path.exists(STATE_FILE):
    save_state(DEFAULT_STATE)


# ============== API 路由 ==============

@app.route("/", methods=["GET"])
def index():
    with open(os.path.join(FRONTEND_DIR, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace("{{VERSION_TIMESTAMP}}", VERSION_TIMESTAMP)
    resp = make_response(html)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    return resp


@app.route("/agents", methods=["GET"])
def get_agents():
    """获取 Agent 列表 - 包含团队 Agent 和访客"""
    # 这里优先从调度系统读取
    scheduler_agents = get_agent_status_from_scheduler()
    
    # 添加访客
    for guest in _get_all_guests():
        session_id = guest.get("session_id", "")
        scheduler_agents.append({
            "agentId": f"guest_{session_id[:8]}",
            "name": guest.get("name", "访客"),
            "isMain": False,
            "isGuest": True,
            "session_id": session_id,
            "key": guest.get("key", ""),
            "state": guest.get("state", "idle"),
            "detail": guest.get("bubble", ""),
            "area": guest.get("area", "breakroom"),
            "x": guest.get("x", 0),
            "y": guest.get("y", 0),
            "anim": guest.get("anim", "idle"),
            "updated_at": guest.get("last_update", datetime.now().isoformat()),
            "source": "guest"
        })
    
    # 如果没有调度数据，使用默认
    if not scheduler_agents:
        scheduler_agents = [
            {
                "agentId": "product-manager",
                "name": "产品-埃姆林",
                "isMain": False,
                "state": "idle",
                "detail": "等待任务中...",
                "updated_at": datetime.now().isoformat(),
                "area": "breakroom",
                "source": "scheduler"
            },
            {
                "agentId": "architect", 
                "name": "架构-莎伦",
                "isMain": False,
                "state": "idle",
                "detail": "等待任务中...",
                "updated_at": datetime.now().isoformat(),
                "area": "breakroom",
                "source": "scheduler"
            },
            {
                "agentId": "dev-engineer",
                "name": "开发-阿尔杰", 
                "isMain": False,
                "state": "idle",
                "detail": "等待任务中...",
                "updated_at": datetime.now().isoformat(),
                "area": "breakroom",
                "source": "scheduler"
            },
            {
                "agentId": "qa-tester",
                "name": "质量-伦纳德",
                "isMain": False,
                "state": "idle", 
                "detail": "等待任务中...",
                "updated_at": datetime.now().isoformat(),
                "area": "breakroom",
                "source": "scheduler"
            },
            {
                "agentId": "sre-engineer",
                "name": "运维-嘉德丽雅",
                "isMain": False,
                "state": "idle",
                "detail": "等待任务中...",
                "updated_at": datetime.now().isoformat(),
                "area": "breakroom",
                "source": "scheduler"
            }
        ]
    
    return jsonify(scheduler_agents)


@app.route("/tasks", methods=["GET"])
def get_tasks():
    """获取任务列表 - 从调度系统读取"""
    tasks = get_scheduler_tasks()
    return jsonify(tasks)


@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status": "ok", 
        "timestamp": datetime.now().isoformat(),
        "source": "scheduler"
    })


@app.route("/status", methods=["GET"])
def get_status():
    """获取主 Agent 状态（优先读取存储状态）"""
    # 优先读取存储的状态文件
    state = load_state()
    if state and state.get("state"):
        return jsonify({
            "state": state.get("state", "idle"),
            "detail": state.get("detail", "..."),
            "progress": state.get("progress", 0),
            "task": None
        })
    # 如果没有存储状态，返回默认
    return jsonify(DEFAULT_STATE)


@app.route("/set_state", methods=["POST"])
def set_state_endpoint():
    try:
        data = request.get_json()
        state = load_state()
        if "state" in data:
            state["state"] = data["state"]
        if "detail" in data:
            state["detail"] = data["detail"]
        state["updated_at"] = datetime.now().isoformat()
        save_state(state)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)}), 500


# ============== 访客系统 API ==============

@app.route("/api/guests", methods=["GET"])
def get_guests():
    """获取当前访客列表"""
    return jsonify(_get_all_guests())


@app.route("/api/guests/<session_id>", methods=["GET"])
def get_guest(session_id):
    """获取单个访客信息"""
    guest = _get_guest(session_id)
    if not guest:
        return jsonify({"error": "Guest not found"}), 404
    return jsonify(guest)


@app.route("/api/guest/join", methods=["POST"])
def join_office():
    """
    访客加入塔罗会
    支持固定可复用 Join Key (ocj_starteam01~08)
    """
    data = request.get_json()
    key = data.get("key", "").strip()
    name = data.get("name", "访客")
    agent_id = data.get("agent_id", "")
    
    if not key:
        return jsonify({"error": "Join key is required"}), 400
    
    # 验证 Join Key
    join_keys = load_join_keys()
    key_info = None
    for k in join_keys.get("keys", []):
        if k["key"] == key:
            key_info = k
            break
    
    if not key_info:
        return jsonify({"error": "Invalid join key"}), 401
    
    # 并发控制：检查当前 key 的使用数量
    with join_lock:
        current_count = _count_guests_by_key(key)
        max_concurrent = key_info.get("maxConcurrent", 3)
        
        if current_count >= max_concurrent:
            return jsonify({
                "error": "Concurrent limit reached",
                "message": f"Key {key} 已达到并发上限 {max_concurrent}"
            }), 429
        
        # 创建访客会话
        session_id = str(uuid.uuid4())
        guest = {
            "session_id": session_id,
            "key": key,
            "name": name,
            "agent_id": agent_id,
            "state": "idle",
            "area": "breakroom",
            "bubble": "",
            "x": 0,
            "y": 0,
            "anim": "idle",
            "joined_at": datetime.now().isoformat(),
            "last_update": datetime.now().isoformat()
        }
        _set_guest(session_id, guest)
        
        return jsonify({
            "success": True,
            "session_id": session_id,
            "guest": guest
        })


@app.route("/api/guest/<session_id>/leave", methods=["POST"])
def leave_office(session_id):
    """访客离开塔罗会"""
    with join_lock:
        guest = _get_guest(session_id)
        if guest:
            _del_guest(session_id)
            return jsonify({"success": True, "message": "Left office"})
        return jsonify({"error": "Session not found"}), 404


@app.route("/api/guest/<session_id>/state", methods=["POST"])
def update_guest_state(session_id):
    """更新访客状态"""
    data = request.get_json()
    
    with join_lock:
        guest = _get_guest(session_id)
        if not guest:
            return jsonify({"error": "Session not found"}), 404
        
        # 更新允许的字段
        allowed_fields = ["state", "area", "bubble", "x", "y", "anim"]
        for field in allowed_fields:
            if field in data:
                guest[field] = data[field]
        
        # 状态 -> 区域 自动映射
        if "state" in data and "area" not in data:
            guest["area"] = STATUS_TO_AREA.get(data["state"], "breakroom")
        
        guest["last_update"] = datetime.now().isoformat()
        
        _set_guest(session_id, guest)
        
        return jsonify({"success": True, "guest": guest})
        
        guest["last_update"] = datetime.now().isoformat()
        
        return jsonify({"success": True, "guest": guest})


def load_join_keys():
    """加载 Join Keys 配置"""
    if os.path.exists(JOIN_KEYS_FILE):
        try:
            with open(JOIN_KEYS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"keys": []}


@app.route("/api/keys", methods=["GET"])
def get_keys():
    """获取 Join Keys 列表"""
    join_keys = load_join_keys()
    
    # 补充当前使用状态
    for k in join_keys.get("keys", []):
        key = k["key"]
        k["current_count"] = _count_guests_by_key(key)
        k["available"] = k["current_count"] < k.get("maxConcurrent", 3)
    
    return jsonify(join_keys)


if __name__ == "__main__":
    print("=" * 50)
    print("塔罗会 - 调度系统接入版")
    print("=" * 50)
    print(f"调度数据库: {SCHEDULER_DB}")
    print("监听: http://0.0.0.0:18801")
    print("=" * 50)
    
    app.run(host="0.0.0.0", port=18801, debug=False)
