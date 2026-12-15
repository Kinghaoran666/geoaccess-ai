# -*- coding: utf-8 -*-
"""
生产模式启动脚本（Waitress）
============================
Waitress 是纯 Python 的 WSGI 服务器，Windows 下无需编译扩展即可多线程对外服务，
适合课堂演示时把平台“发布”到本机/局域网，供他人用浏览器或 GIS 客户端访问。
"""
import os
import sys

from waitress import serve

# 保证从任意工作目录启动都能正确导入项目内的包
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from app import create_app, local_ip  # noqa: E402  （需在 sys.path 设置后导入）


def main():
    port = int(os.environ.get("PORT", "5000"))
    application = create_app()
    ip = local_ip()
    print("=" * 64)
    print(" GeoAccess AI · 连云港市公共服务设施可达性与覆盖分析平台")
    print(" 服务已发布（Waitress 多线程）：")
    print("   本机地址   http://127.0.0.1:%d" % port)
    print("   局域网地址 http://%s:%d" % (ip, port))
    print("   接口文档   http://127.0.0.1:%d/api/services" % port)
    print(" 按 Ctrl+C 停止服务")
    print("=" * 64)
    serve(application, host="0.0.0.0", port=port, threads=8, channel_timeout=60)


if __name__ == "__main__":
    main()
