@echo off
cd /d "%~dp0"
if exist D:\.cargo\bin\cargo.exe (
 set "CARGO_HOME=D:\.cargo"
 set "RUSTUP_HOME=D:\.rustup"
 set "PATH=D:\.cargo\bin;%PATH%"
)
set "VC=E:\VisualStudio\VC\Tools\MSVC\14.42.34433"
set "SDK=%CD%\target\microsoft.windows.sdk.cpp"
if exist "%SDK%.x64\c\um\x64\kernel32.lib" (
 set "LIB=%SDK%.x64\c\um\x64;%SDK%.x64\c\ucrt\x64;%VC%\lib\x64;%LIB%"
 set "PATH=%VC%\bin\Hostx64\x64;%SDK%\c\bin\10.0.26100.0\x64;%PATH%"
 set "INCLUDE=%VC%\include;%SDK%\c\Include\10.0.26100.0\ucrt;%SDK%\c\Include\10.0.26100.0\um;%SDK%\c\Include\10.0.26100.0\shared;%INCLUDE%"
)
cargo %*
