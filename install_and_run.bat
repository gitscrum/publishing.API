@echo off
REM Photo Duplicate Finder - Launcher Windows
REM Ce script installe les dépendances et lance l'application.

echo ============================================
echo   Photo Duplicate Finder
echo ============================================
echo.

REM Vérifie que Python est disponible
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python n'est pas installe ou n'est pas dans le PATH.
    echo Telechargez Python sur https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [1/2] Installation des dependances...
python -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo [ERREUR] Echec de l'installation des dependances.
    pause
    exit /b 1
)

echo [2/2] Lancement de l'application...
python photo_duplicate_finder.py

pause
