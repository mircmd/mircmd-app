@echo off
call .venv\Scripts\activate

call resources.cmd

call .venv\Scripts\activate

call cxfreeze bdist_msi

call .venv\Scripts\deactivate
