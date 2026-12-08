@echo off
chcp 65001 >nul
setlocal
echo 正在尝试为 Windows 防火墙放行 TCP 8765 端口（以便 iOS 手机同 Wi-Fi 访问）...
netsh advfirewall firewall delete rule name="Sakamichi Blog Grabber (8765)" >nul 2>&1
netsh advfirewall firewall add rule name="Sakamichi Blog Grabber (8765)" dir=in action=allow protocol=TCP localport=8765
if errorlevel 1 (
    echo.
    echo [提示] 请右键点击本文件，选择「以管理员身份运行」！
) else (
    echo.
    echo [成功] 已放行 8765 端口！现在 iPhone 在同一 Wi-Fi 下即可直接扫码访问。
)
echo.
pause
