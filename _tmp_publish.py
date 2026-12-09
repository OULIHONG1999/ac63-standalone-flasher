# -*- coding: utf-8 -*-
"""通过 GitHub REST API 把本地目录发布成一个仓库（单次提交，不依赖 git.exe）。"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO_DIR = r"E:\WORK\JIELI\个人项目工程\fw-AC63_无线声控灯带控制器\ac63-downloader"
OWNER = "OULIHONG1999"
NAME = "ac63-standalone-flasher"
DESC = ("AC632N/BD19 自研下载器：不依赖官方工具，用明文 CDB 协议完成烧写。"
        "含协议规格、可运行实现、实测数据与踩坑清单。")
API = "https://api.github.com"


def token():
    out = subprocess.run([r"C:\Program Files\GitHub CLI\gh.exe", "auth", "token"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("取不到 token: " + out.stderr)
    return out.stdout.strip()


TOK = token()


def call(method, path, body=None):
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOK)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


# 1. 仓库
st, me = call("GET", "/user")
print("登录身份:", me.get("login"))
st, repo = call("GET", f"/repos/{OWNER}/{NAME}")
if st == 200:
    print("仓库已存在，继续推送:", repo["html_url"])
else:
    st, repo = call("POST", "/user/repos", {
        "name": NAME, "description": DESC, "private": False,
        "has_issues": True, "has_wiki": False, "auto_init": False,
    })
    if st not in (200, 201):
        sys.exit(f"建仓失败 {st}: {repo}")
    print("仓库已建:", repo["html_url"])

# 1.5 空仓库无法直接用 Git Data API，先用 contents API 落一个初始提交
seed = open(os.path.join(REPO_DIR, ".gitignore"), "rb").read()
st, r0 = call("PUT", f"/repos/{OWNER}/{NAME}/contents/.gitignore", {
    "message": "初始化仓库", "content": base64.b64encode(seed).decode()})
if st not in (200, 201):
    sys.exit(f"初始提交失败 {st}: {r0}")
base_commit = r0["commit"]["sha"]
base_tree = r0["commit"]["tree"]["sha"]
print("初始提交:", base_commit[:12])

# 2. blobs
entries = []
skip_dirs = {"__pycache__", ".git"}
for root, dirs, files in os.walk(REPO_DIR):
    dirs[:] = [d for d in dirs if d not in skip_dirs]
    for fn in sorted(files):
        full = os.path.join(root, fn)
        rel = os.path.relpath(full, REPO_DIR).replace("\\", "/")
        raw = open(full, "rb").read()
        st, blob = call("POST", f"/repos/{OWNER}/{NAME}/git/blobs", {
            "content": base64.b64encode(raw).decode(), "encoding": "base64"})
        if st not in (200, 201):
            sys.exit(f"blob 失败 {rel}: {st} {blob}")
        entries.append({"path": rel, "mode": "100755" if fn.endswith(".py") else "100644",
                        "type": "blob", "sha": blob["sha"]})
        print(f"  blob {rel}")
        time.sleep(0.05)

# 3. tree / commit / ref
st, tree = call("POST", f"/repos/{OWNER}/{NAME}/git/trees", {"tree": entries})
if st not in (200, 201):
    sys.exit(f"tree 失败: {st} {tree}")

msg = ("初始提交：AC63 自研下载器\n\n"
       "- 协议规格（CDB 布局、命令表、写保护、启动流程）\n"
       "- 可运行实现 jl_own.py / jl_lib.py\n"
       "- 逆向时间线与踩坑证伪清单\n"
       "- 官方抓包命令分布分解\n"
       "- 历史笔记归档（含已作废结论）\n")
st, commit = call("POST", f"/repos/{OWNER}/{NAME}/git/commits",
                  {"message": msg, "tree": tree["sha"], "parents": [base_commit]})
if st not in (200, 201):
    sys.exit(f"commit 失败: {st} {commit}")

st, ref = call("PATCH", f"/repos/{OWNER}/{NAME}/git/refs/heads/main",
               {"sha": commit["sha"], "force": True})
if st not in (200, 201):
    sys.exit(f"ref 失败: {st} {ref}")

call("PATCH", f"/repos/{OWNER}/{NAME}", {"default_branch": "main"})
print("\n完成 ->", repo["html_url"])
print("commit:", commit["sha"][:12], f"({len(entries)} 文件)")