@echo off
chcp 65001 >nul
cd /d "F:\WorkBuddy\2026-11-10-23-52-40\modview-v169"
"C:\Users\Administrator\Desktop\新建文件夹\blender 订单\9.27\工具\_build\py38full\python.exe" modobjects_viewer.py
if errorlevel 1 pause
