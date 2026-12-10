#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACP WebSocket 客户端（协议按 CDP 抓包还原）
流程：initialize → session/list → session/load → session/prompt
"""
import json, time

def log(*a): print("[ACP]", *a, flush=True)


def run_acp_command(ws_url, command, timeout=120, cookies=None, cwd="/root/workspace"):
    """返回 (ok, outputs, raw_log)"""
    try:
        from websocket import create_connection
    except ImportError as e:
        log(f"❌ import websocket 失败: {e}")
        return False, [], [f"IMPORT_ERROR: {e}"]

    headers = [
        "Origin: https://devstation.developer.huaweicloud.com",
        "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ]
    if cookies:
        headers.append(f"Cookie: {cookies}")

    log(f"连接 {ws_url[:95]}")
    try:
        ws = create_connection(ws_url, header=headers, timeout=timeout,
                               enable_multithread=True, suppress_origin=False)
    except Exception as e:
        log(f"❌ 连接失败: {str(e)[:250]}")
        return False, [], [f"CONNECT_ERROR: {e}"]

    log("✅ WS 已连接")
    raw = []
    outputs = []
    session_id = None
    _id = [0]

    def send(method, params, wait_result=True, wait_sec=20):
        _id[0] += 1
        rid = _id[0]
        msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        log(f"  → {method} (id={rid})")
        ws.send(json.dumps(msg))
        if not wait_result:
            return rid, None
        t0 = time.time()
        while time.time() - t0 < wait_sec:
            try:
                ws.settimeout(2)
                m = ws.recv()
            except Exception:
                continue
            if not m:
                continue
            raw.append(m[:1500])
            try:
                j = json.loads(m)
                if j.get("method") == "ping":
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": None, "result": "pong"}))
                    continue
                if j.get("id") == rid:
                    return rid, j
            except Exception:
                pass
        log(f"  ⚠️ {method} 等待超时")
        return rid, None

    try:
        # ① initialize
        _, r = send("initialize", {
            "protocolVersion": 1,
            "capabilities": {"session": {}, "elicitation": {"form": {}}},
            "clientCapabilities": {"session": {}, "elicitation": {"form": {}}},
            "info": {"name": "ai-devSpace", "title": "AI DevSpace", "version": "1.0.0"},
            "clientInfo": {"name": "ai-devSpace", "title": "AI DevSpace", "version": "1.0.0"},
        })
        if r and "result" in r:
            log(f"  initialize OK: {json.dumps(r['result'].get('agentInfo', {}), ensure_ascii=False)}")

        # ② session/list
        _, r = send("session/list", {})
        sessions = ((r or {}).get("result") or {}).get("sessions") or []
        log(f"  session/list → {len(sessions)} 个会话")
        if sessions:
            session_id = sessions[0].get("sessionId")
            log(f"  用已有 sessionId: {session_id}")

        # ③ session/load（加载会话，拿到完整上下文）
        if session_id:
            _, r = send("session/load", {
                "sessionId": session_id, "mcpServers": [], "cwd": cwd
            }, wait_sec=25)
            log(f"  session/load 完成")

        if not session_id:
            log("❌ 没有可用 sessionId")
            ws.close()
            return False, [], raw

        # ④ session/prompt 发命令
        _id[0] += 1
        rid = _id[0]
        log(f"  → session/prompt: {command[:70]}")
        ws.send(json.dumps({
            "jsonrpc": "2.0", "id": rid, "method": "session/prompt",
            "params": {"sessionId": session_id,
                       "prompt": [{"type": "text", "text": command}]}
        }))

        t0 = time.time()
        done = False
        while time.time() - t0 < timeout:
            try:
                ws.settimeout(3)
                m = ws.recv()
            except Exception:
                if done:
                    break
                continue
            if not m:
                break
            raw.append(m[:2000])
            try:
                j = json.loads(m)
                if j.get("method") == "ping":
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": None, "result": "pong"}))
                    continue
                if j.get("method") == "session/update":
                    u = (j.get("params") or {}).get("update") or {}
                    su = u.get("sessionUpdate")
                    if su == "tool_call":
                        ri = u.get("rawInput") or {}
                        log(f"    tool_call: {json.dumps(ri, ensure_ascii=False)[:180]}")
                    elif su == "tool_call_update":
                        ro = u.get("rawOutput") or {}
                        if "result" in ro:
                            outputs.append(ro["result"])
                            log(f"    ✅ 输出: {str(ro['result'])[:250]}")
                        if u.get("status") == "completed":
                            done = True
                if j.get("id") == rid and "result" in j:
                    log(f"    结束: {json.dumps(j['result'], ensure_ascii=False)[:150]}")
                    done = True
                    break
            except Exception:
                pass
            if done:
                break
    except Exception as e:
        log(f"❌ 异常: {str(e)[:200]}")
        raw.append(f"EXC: {e}")
    finally:
        try:
            ws.close()
        except Exception:
            pass

    ok = len(outputs) > 0
    log(f"完成 ok={ok}, 输出 {len(outputs)} 条")
    return ok, outputs, raw
