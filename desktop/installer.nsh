; What the setup file does besides copying files. The folder keeps .env, data and config\objekte.yaml at all times.
; The messages are German, the file is UTF-8 with BOM for NSIS.

; The manual invites to change this file, so the version on the PC stays, at an update and at a removal. A copy that is
; already there comes from an installation that was interrupted: it is the one of the person.
!define OWN_RULES "$INSTDIR\app\config\mailregeln.yaml"
!macro PutOwnRulesAside
  ${IfNot} ${FileExists} "${OWN_RULES}.eigene"
    Rename "${OWN_RULES}" "${OWN_RULES}.eigene"
  ${EndIf}
!macroend
!macro BringOwnRulesBack
  ${If} ${FileExists} "${OWN_RULES}.eigene"
    Delete "${OWN_RULES}"
    Rename "${OWN_RULES}.eigene" "${OWN_RULES}"
  ${EndIf}
!macroend

; Windows knows the program by PRODUCTNAME, which never changes. People see SHOWN_NAME, which scripts/paket.py defines.
!macro NameShortcut FOLDER FROM TO
  !if "${FROM}" != "${TO}"
    !insertmacro IsShortcutTarget "${FOLDER}\${FROM}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $0
    ${If} $0 = 1
      Delete "${FOLDER}\${TO}.lnk"
      Rename "${FOLDER}\${FROM}.lnk" "${FOLDER}\${TO}.lnk"
    ${EndIf}
  !endif
!macroend

!macro NSIS_HOOK_PREFINISHPAGE
  !ifndef SHOWN_NAME
    !define SHOWN_NAME "${PRODUCTNAME}"
  !endif
  Name "${SHOWN_NAME}"

  ; The template inserts this between its pages and the language, so a function can be added here.
  ; A double click installs at once and opens the program, the first time and for a new version. Without it, the
  ; template asks for a folder, and whether to uninstall first. Only an older version over a newer one still asks.
  Var InstalledAtOnce
  !define MUI_CUSTOMFUNCTION_GUIINIT InstallAtOnce
  Function InstallAtOnce
    ReadRegStr $0 SHCTX "${UNINSTKEY}" "DisplayVersion"
    ${If} $0 != ""
      nsis_tauri_utils::SemverCompare "${VERSION}" $0
      Pop $1
      ${If} $1 = -1
        Return
      ${EndIf}
    ${EndIf}
    StrCpy $PassiveMode 1
    StrCpy $UpdateMode 1
    StrCpy $InstalledAtOnce 1
  FunctionEnd
!macroend

!macro NSIS_HOOK_POSTINSTALL
  !insertmacro BringOwnRulesBack
  ${If} $InstalledAtOnce = 1
    ; The template makes no shortcuts in update mode, so this way of installing left a program that nobody could find.
    ; They are made once: who deletes one does not get it back with the next version. Removing the program forgets this.
    ReadRegStr $0 SHCTX "${UNINSTKEY}" "ShortcutsMade"
    ${If} $0 == ""
      StrCpy $UpdateMode 0
      Call CreateOrUpdateStartMenuShortcut
      Call CreateOrUpdateDesktopShortcut
      StrCpy $UpdateMode 1
      WriteRegStr SHCTX "${UNINSTKEY}" "ShortcutsMade" "1"
    ${EndIf}
  ${EndIf}
  !insertmacro NameShortcut "$SMPROGRAMS" "${PRODUCTNAME}" "${SHOWN_NAME}"
  !insertmacro NameShortcut "$DESKTOP" "${PRODUCTNAME}" "${SHOWN_NAME}"
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayName" "${SHOWN_NAME}"
  ${If} $InstalledAtOnce = 1
    nsis_tauri_utils::RunAsUser "$INSTDIR\${MAINBINARYNAME}.exe" ""
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  ; The running start page uses the files in .venv. An update that needs another Python could not replace them.
  ${If} ${FileExists} "$INSTDIR\app\.venv\*.*"
  ${AndIf} ${FileExists} "$INSTDIR\uv.exe"
    SetOutPath "$INSTDIR\app"
    nsExec::Exec '"$INSTDIR\uv.exe" run --no-sync --quiet steuer startseite --stop'
    Pop $0
    SetOutPath "$INSTDIR"
  ${EndIf}
  !insertmacro PutOwnRulesAside
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ${If} ${FileExists} "$INSTDIR\app\.venv\*.*"
    DetailPrint "Der Assistent wird beendet"
    SetOutPath "$INSTDIR\app"
    stop_again:
    ; `cmd /c` with an empty input, because the command waits for choices.
    nsExec::Exec 'cmd /c ""$INSTDIR\uv.exe" run --no-sync --quiet steuer programm beenden < nul"'
    Pop $0
    ${If} $0 != 0
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Die Dienste in Docker sind noch nicht beendet. Bitte öffnen Sie Docker Desktop, warten Sie einen Moment und klicken Sie auf „Wiederholen“.$\n$\nMit „Abbrechen“ wird das Programm trotzdem entfernt. Die Dienste starten dann wieder, sobald Docker Desktop läuft." /SD IDCANCEL IDRETRY stop_again
    ${EndIf}
    SetOutPath "$TEMP"
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR\app\.env"
    !insertmacro PutOwnRulesAside
  ${EndIf}
  ${If} $UpdateMode <> 1 ; the template removes the shortcuts it has made
    !insertmacro NameShortcut "$SMPROGRAMS" "${SHOWN_NAME}" "${PRODUCTNAME}"
    !insertmacro NameShortcut "$DESKTOP" "${SHOWN_NAME}" "${PRODUCTNAME}"
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  !insertmacro BringOwnRulesBack
  RMDir /r "$LOCALAPPDATA\${BUNDLEID}" ; the memory of the window, with the key of the start page
  ; Only what Python has made from the files of the program.
  RMDir /r "$INSTDIR\app\.venv"
  RMDir /r "$INSTDIR\app\src"
  RMDir /r "$INSTDIR\app\scripts\__pycache__"
  RMDir "$INSTDIR\app\scripts"
  ; The log, and then only folders that are empty. After a real setup they are not.
  Delete "$INSTDIR\app\data\programm.log"
  RMDir "$INSTDIR\app\data"
  RMDir "$INSTDIR\app\config"
  RMDir "$INSTDIR\app"
  RMDir "$INSTDIR"
  ${If} ${FileExists} "$INSTDIR\app\.env"
  ${AndIf} $UpdateMode <> 1
    MessageBox MB_OK|MB_ICONINFORMATION "Das Programm ist entfernt. Ihre Belege, die Sicherung, die Datenbank und die Passwörter sind noch da.$\n$\nDie Passwörter liegen in $INSTDIR\app. Ohne diesen Ordner lässt sich das Archiv nicht mehr öffnen, auch nicht nach einer neuen Installation." /SD IDOK
  ${EndIf}
!macroend
