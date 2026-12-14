@echo off
setlocal
rem Build the universal LSPosed tracker module using local Android SDK + JDK.
rem Requires: JDK 17/21 (JAVA_HOME or on PATH), Android SDK android-34 + build-tools 34.0.0.
set ROOT=%~dp0
if "%ROOT:~-1%"=="\" set ROOT=%ROOT:~0,-1%

set SDK=%ANDROID_SDK_ROOT%
if not defined SDK set SDK=%ANDROID_HOME%
if not defined SDK set SDK=%LOCALAPPDATA%\Android\Sdk
set BT=%SDK%\build-tools\34.0.0
set ANDROID_JAR=%SDK%\platforms\android-34\android.jar
set API=%~dp0..\libs\api-82.jar
set KS=%ROOT%\debug.keystore

if defined JAVA_HOME (
  set JAVAC=%JAVA_HOME%\bin\javac.exe
  set JAR=%JAVA_HOME%\bin\jar.exe
  set KEYTOOL=%JAVA_HOME%\bin\keytool.exe
) else (
  set JAVAC=javac
  set JAR=jar
  set KEYTOOL=keytool
)

if not exist "%ANDROID_JAR%" (
  echo Missing android.jar: %ANDROID_JAR%
  echo Set ANDROID_SDK_ROOT or install Android SDK platform android-34.
  exit /b 1
)
if not exist "%API%" (
  echo Missing XposedBridge API jar: %API%
  exit /b 1
)

if not exist "%KS%" (
  echo == Generating local debug keystore ==
  "%KEYTOOL%" -genkeypair -v -keystore "%KS%" -storepass android -keypass android ^
    -alias shuzhi -keyalg RSA -keysize 2048 -validity 10000 ^
    -dname "CN=ShuzhiTracker, OU=OpenSource, O=Local, L=Local, ST=Local, C=CN"
  if errorlevel 1 exit /b 1
)

if exist "%ROOT%\out" rmdir /s /q "%ROOT%\out"
mkdir "%ROOT%\out"
mkdir "%ROOT%\out\classes"

echo == javac ==
"%JAVAC%" -source 8 -target 8 -nowarn -encoding UTF-8 -bootclasspath "%ANDROID_JAR%" ^
  -cp "%API%" -d "%ROOT%\out\classes" ^
  "%ROOT%\src\com\shuzhi\tracker\MainActivity.java" ^
  "%ROOT%\src\com\shuzhi\tracker\OverlayService.java" ^
  "%ROOT%\src\com\shuzhi\bfix\HookMain.java" ^
  "%ROOT%\src\com\shuzhi\bfix\TrackHook.java" ^
  "%ROOT%\src\com\shuzhi\bfix\NetHook.java"
if errorlevel 1 exit /b 1

echo == d8 ==
"%JAR%" cf "%ROOT%\out\classes.jar" -C "%ROOT%\out\classes" .
if errorlevel 1 exit /b 1
call "%BT%\d8.bat" --lib "%ANDROID_JAR%" --min-api 26 --output "%ROOT%\out" "%ROOT%\out\classes.jar"
if errorlevel 1 exit /b 1

echo == aapt2 link ==
call "%BT%\aapt2.exe" link -o "%ROOT%\out\base.apk" -I "%ANDROID_JAR%" ^
  --manifest "%ROOT%\AndroidManifest.xml" -A "%ROOT%\assets" --auto-add-overlay
if errorlevel 1 exit /b 1

echo == add dex ==
python "%ROOT%\adddex.py"
if errorlevel 1 exit /b 1

echo == align + sign ==
call "%BT%\zipalign.exe" -f 4 "%ROOT%\out\unsigned.apk" "%ROOT%\out\aligned.apk"
if errorlevel 1 exit /b 1
call "%BT%\apksigner.bat" sign --ks "%KS%" --ks-pass pass:android --key-pass pass:android ^
  --ks-key-alias shuzhi --out "%ROOT%\out\shuzhi-tracker.apk" "%ROOT%\out\aligned.apk"
if errorlevel 1 exit /b 1

echo == done ==
dir "%ROOT%\out\shuzhi-tracker.apk"
