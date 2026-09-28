' ============================================================
'  Steam Achievement Tool - silent launcher (no console window)
'  Prefers a bundled "python\pythonw.exe", else uses PATH pythonw.
'  Messages are ASCII on purpose: wscript shows non-ASCII as mojibake.
' ============================================================
Option Explicit

Dim fso, shell, root, mainPy, pythonw, bundled
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

root = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = root

mainPy = fso.BuildPath(root, "main.py")
If Not fso.FileExists(mainPy) Then
    MsgBox "main.py not found next to this script." & vbCrLf & _
           "Please unzip the whole folder and do not move this file alone.", _
           16, "Steam Achievement Tool"
    WScript.Quit 1
End If

' 1) green package: prefer python\pythonw.exe shipped next to main.py
bundled = fso.BuildPath(fso.BuildPath(root, "python"), "pythonw.exe")
If fso.FileExists(bundled) Then
    pythonw = """" & bundled & """"
Else
    ' 2) fall back to pythonw.exe from PATH
    pythonw = "pythonw.exe"
End If

On Error Resume Next
shell.Run pythonw & " """ & mainPy & """", 0, False
If Err.Number <> 0 Then
    Err.Clear
    MsgBox "Python was not found on this computer, so the tool cannot start." & vbCrLf & vbCrLf & _
           "Either:" & vbCrLf & _
           "  1. Install 64-bit Python 3.8+ from python.org" & vbCrLf & _
           "     (tick 'Add python.exe to PATH' during setup), or" & vbCrLf & _
           "  2. Use the green package that ships a 'python' folder" & vbCrLf & _
           "     next to main.py." & vbCrLf & vbCrLf & _
           "Note: 32-bit Python is NOT supported (steam_api64.dll is 64-bit).", _
           48, "Steam Achievement Tool"
    WScript.Quit 1
End If
On Error Goto 0
