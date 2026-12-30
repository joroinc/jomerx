@echo off
setlocal
set "PATH=D:\Projects\Jomerx\.tools\node-v22.14.0-win-x64;D:\Projects\Jomerx\.tools\shopify-cli\node_modules\.bin;%PATH%"
cd /d D:\Projects\Jomerx\apps\po_to_draft_order
echo ============================================================
echo   JOMERX PO - Pushing shopify.app.toml (GDPR Webhooks)
echo ============================================================
echo.
call shopify app deploy --allow-updates --no-input
echo.
echo Done! You can now click "Run" on Automated checks in Shopify Partners.
pause
