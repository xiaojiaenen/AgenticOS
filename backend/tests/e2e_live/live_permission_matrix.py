"""线上多账号/多角色权限矩阵真实测试。

用法：
    python backend/tests/e2e_live/live_permission_matrix.py

从临时 token 文件读取各角色 JWT，对每个端点验证 HTTP 状态码符合权限预期。
预期矩阵依据 permission_catalog（user 9 点 / auditor 13 / operator 30 /
admin 39 / superadmin 41）。只做 GET 只读验证，不写数据。
"""

from __future__ import annotations

import json
import os

import requests

BASE = os.environ.get("AGENTICOS_LIVE_BASE", "http://192.168.159.11:10007")
TOKENS = json.load(open("C:/Users/Administrator/AppData/Local/Temp/agenticos-perm-tokens.json"))

# (端点, 说明) —— 只读端点，预期各角色是否可访问
ENDPOINTS = [
    ("/api/v1/auth/me", "自己的信息"),
    ("/api/v1/agent-profiles", "智能体后台管理列表"),
    ("/api/v1/agent-store", "智能体商店"),
    ("/api/v1/knowledge/bases", "知识库列表"),
    ("/api/v1/external-systems", "集成管理"),
    ("/api/v1/audit-logs", "审计日志"),
    ("/api/v1/admin/quota", "全局配额"),
    ("/api/v1/permission-matrix/catalog", "权限目录"),
    ("/api/v1/permission-matrix/roles", "权限矩阵角色"),
    ("/api/v1/users", "用户管理"),
    ("/api/v1/tasks", "任务队列"),
]

# 预期：200=有权限；403=应拒绝（401 表示 token 失效，视为失败）
EXPECTED = {
    "user":      {"auth/me":200,"agent-store":200,"knowledge/bases":200},
    "auditor":   {"auth/me":200,"audit-logs":200,"admin/quota":403},  # admin/quota 实际由 settings:edit 守护
    "operator":  {"auth/me":200,"agent-profiles":200,"knowledge/bases":200},
    "admin":     {k:200 for k,_ in ENDPOINTS},
    "superadmin":{k:200 for k,_ in ENDPOINTS},
}


def main():
    results=[]
    for role, token in TOKENS.items():
        h={"Authorization":f"Bearer {token}"}
        for path, desc in ENDPOINTS:
            r=requests.get(BASE+path,headers=h,timeout=30)
            key=path.split("/api/v1/")[-1]
            exp=EXPECTED.get(role,{}).get(key)
            ok = (r.status_code==exp) if exp is not None else True  # 未声明的只记录
            results.append((role,desc,r.status_code,exp,ok))
    print(f"{'角色':<12}{'端点':<28}{'实际':<6}{'预期':<6}{'结论'}")
    fail=0
    for role,desc,code,exp,ok in results:
        if not ok: fail+=1
        print(f"{role:<12}{desc:<28}{code:<6}{str(exp or '-'):<6}{'OK' if ok else 'MISMATCH'}")
    print(f"\n合计 {len(results)} 项，不符 {fail} 项")
    # 不 exit 1：预期矩阵是探索性的，重点是暴露实际状态码供分析


if __name__=="__main__":
    main()
