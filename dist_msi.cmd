@echo off
call .venv\Scripts\activate

call .\resources.cmd

call .venv\Scripts\activate

for /f %%v in ('python mir_commander\__init__.py') do set APP_VERSION=%%v
call cxfreeze bdist_msi --output-name MirCommander-%APP_VERSION%-win64.msi

call .venv\Scripts\deactivate
