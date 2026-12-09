@echo off
setlocal EnableExtensions
chcp 65001 >nul
call "%~dp0..\Setup.bat" %*
exit /b %ERRORLEVEL%
