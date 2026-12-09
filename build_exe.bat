@echo off
cd /d "%~dp0"
".venv\Scripts\pyinstaller.exe" --noconfirm --clean --onefile --windowed --name "看盘小助手" --icon "app.ico" ^
  --exclude-module PySide6.QtNetwork ^
  --exclude-module PySide6.QtQml ^
  --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.QtQuickWidgets ^
  --exclude-module PySide6.QtSql ^
  --exclude-module PySide6.QtOpenGL ^
  --exclude-module PySide6.QtOpenGLWidgets ^
  --exclude-module PySide6.QtPrintSupport ^
  --exclude-module PySide6.QtTest ^
  --exclude-module PySide6.QtXml ^
  --exclude-module PySide6.QtDBus ^
  --exclude-module PySide6.QtConcurrent ^
  --exclude-module tkinter ^
  --exclude-module unittest ^
  --exclude-module pydoc ^
  app.py
if %errorlevel%==0 (
  copy /Y "dist\看盘小助手.exe" "看盘小助手.exe" >nul
  echo Build complete: 看盘小助手.exe
)
pause
