@echo off
cd /d "%~dp0"
title Trading Support Helpdesk Bot - keep this window open
echo ============================================================
echo  Trading Support helpdesk bot
echo  Keep this window OPEN. Minimising is fine.
echo  Closing this window stops the bot.
echo ============================================================
echo.
:loop
python app.py
echo.
echo [%date% %time%] Bot stopped. Restarting in 10 seconds...
echo Close this window now if you meant to stop it.
timeout /t 10 >nul
goto loop
