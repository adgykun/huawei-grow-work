#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACP WebSocket 客户端 - 在华为云 AI Shell 容器里执行命令
协议（本机抓包确认）：
  发: {"jsonrpc":"2.0","id":N,"method":"session/prompt",
       "params":{"sessionId":"acp_xxx","prompt":[{"type":"text","text":"命令"}]}}
  收: session/update → tool_call_update → rawOutput.result
"""
import json, os, sys, time, threading, queue

def log(*a): print("[ACP]", *a, flush=True)


def run_acp_command(ws_url, command, timeout=90, cookies=None, extra_headers=None):
    """连 ACP WS，发命令，收结果。返回 (ok, outputs, raw_log)"""
    try:
        from websocket import create_connection
        log("websocket-client 已加载")
    except ImportError as e:
        log(f"❌ import websocket 失败: {e}")
        try:
            import websockets  # 备选
            log("有 websockets 库，但本函数用 websocket-client 接口")
        except ImportError:
            log("两个库都没有")
        return False, [], [f"IMPORT_ERROR: {e}"]

    headers = []
    if cookies:
        headers.append(f"Cookie: {cookies}")
    if extra_headers:
        for k, v in extra_headers.items():
            headers.append(f"{k}: {v}")
    headers.append("Origin: https://devstation.developer.huaweicloud.com")
    headers.append("User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

    log(f"连接 {ws_url[:90]}...")
    try:
        ws = create_connection(
            ws_url,
            header=headers,
            timeout=timeout,
            enable_multithread=True,
            suppress_origin=False,
        )
    except Exception as e:
        log(f"连接失败: {str(e)[:200]}")
        return False, [], []

    log("✅ WS 已连接")
    raw = []
    outputs = []

    # 先听一会儿，看服务端主动推什么（sessionId 可能在这里给出）
    session_id = None
    try:
        ws.settimeout(6)
        while True:
            try:
                msg = ws.recv()
            except Exception:
                break
            if not msg:
                break
            raw.append(msg[:1500])
            try:
                j = json.loads(msg)
                # 找 sessionId
                p = j.get("params", {})
                sid = p.get("sessionId") or (p.get("update") or {}).get("sessionId")
                if sid:
                    session_id = sid
                    log(f"拿到 sessionId: {sid}")
                    break
                if j.get("method") == "session/update":
                    u = p.get("update", {})
                    if u.get("sessionUpdate") == "available_skills_update":
                        log("收到 skills 列表（会话已就绪）")
                        sid = p.get("sessionId")
                        if sid:
                            session_id = sid
                            break
            except Exception:
                pass
    except Exception:
        pass

    # 如果没拿到 sessionId，尝试新建会话
    if not session_id:
        log("未拿到 sessionId，尝试 session/new")
        try:
            ws.settimeout(15)
            ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "session/new",
                "params": {"cwd": "/root/workspace", "mcpServers": []}
            }))
            t0 = time.time()
            while time.time() - t0 < 15:
                try:
                    msg = ws.recv()
                except Exception:
                    break
                raw.append(msg[:1500])
                try:
                    j = json.loads(msg)
                    if j.get("id") == 1 and "result" in j:
                        session_id = j["result"].get("sessionId")
                        log(f"session/new 返回: {session_id}")
                        break
                except Exception:
                    pass
        except Exception as e:
            log("session/new 失败:", str(e)[:100])

    if not session_id:
        log("❌ 无法获得 sessionId")
        ws.close()
        return False, [], raw

    # 发命令
    req_id = 100
    log(f"发送命令: {command[:80]}")
    try:
        ws.send(json.dumps({
            "jsonrpc": "2.0", "id": req_id, "method": "session/prompt",
            "params": {"sessionId": session_id,
                       "prompt": [{"type": "text", "text": command}]}
        }))
    except Exception as e:
        log("发送失败:", str(e)[:100])
        ws.close()
        return False, [], raw

    # 收结果
    t0 = time.time()
    done = False
    while time.time() - t0 < timeout:
        try:
            ws.settimeout(3)
            msg = ws.recv()
        except Exception:
            if done:
                break
            continue
        if not msg:
            break
        raw.append(msg[:2000])
        try:
            j = json.loads(msg)
            # 心跳
            if j.get("method") == "ping":
                ws.send(json.dumps({"jsonrpc": "2.0", "id": None, "result": "pong"}))
                continue
            # 结果帧
            if j.get("method") == "session/update":
                u = j.get("params", {}).get("update", {})
                su = u.get("sessionUpdate")
                if su == "tool_call":
                    ri = u.get("rawInput", {})
                    log(f"  tool_call: {json.dumps(ri, ensure_ascii=False)[:200]}")
                elif su == "tool_call_update":
                    ro = u.get("rawOutput", {})
                    if "result" in ro:
                        outputs.append(ro["result"])
                        log(f"  ✅ 输出: {ro['result'][:300]}")
                    elif "chunk" in ro:
                        pass  # 流式片段，忽略
                    if u.get("status") == "completed":
                        done = True
                elif su == "agent_message_chunk":
                    pass
            # 结束帧
            if j.get("id") == req_id and "result" in j:
                log(f"  结束: {json.dumps(j['result'], ensure_ascii=False)[:200]}")
                done = True
                break
        except Exception:
            pass
        if done:
            break

    ws.close()
    ok = len(outputs) > 0
    log(f"完成 ok={ok}, 输出 {len(outputs)} 条")
    return ok, outputs, raw


if __name__ == "__main__":
    # 命令行测试
    url = sys.argv[1] if len(sys.argv) > 1 else ""
    cmd = sys.argv[2] if len(sys.argv) > 2 else "echo hello"
    ck = os.environ.get("HW_COOKIE_STR", "")
    ok, outs, raw = run_acp_command(url, cmd, cookies=ck)
    print(json.dumps({"ok": ok, "outputs": outs}, ensure_ascii=False, indent=2))
