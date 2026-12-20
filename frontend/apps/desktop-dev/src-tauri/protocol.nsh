; Resolve the scheme when the hook is expanded, after Tauri defines BUNDLEID.
!macro VORTO_PROTOCOL
  !if "${BUNDLEID}" == "com.vorto.vortoone"
    !define VORTO_SCHEME "vortoone"
  !else if "${BUNDLEID}" == "com.vorto.vortoone.preview"
    !define VORTO_SCHEME "vortoone-preview"
  !endif
!macroend

!macro NSIS_HOOK_POSTINSTALL
  !insertmacro VORTO_PROTOCOL
  !ifdef VORTO_SCHEME
    WriteRegStr SHCTX "Software\Classes\${VORTO_SCHEME}" "" "URL:${PRODUCTNAME} protocol"
    WriteRegStr SHCTX "Software\Classes\${VORTO_SCHEME}" "URL Protocol" ""
    WriteRegStr SHCTX "Software\Classes\${VORTO_SCHEME}\shell\open\command" "" '"$INSTDIR\${MAINBINARYNAME}.exe" "%1"'
    !undef VORTO_SCHEME
  !endif
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  !insertmacro VORTO_PROTOCOL
  !ifdef VORTO_SCHEME
    ReadRegStr $R7 SHCTX "Software\Classes\${VORTO_SCHEME}\shell\open\command" ""
    ${If} $R7 == '"$INSTDIR\${MAINBINARYNAME}.exe" "%1"'
      DeleteRegKey SHCTX "Software\Classes\${VORTO_SCHEME}"
    ${EndIf}
    !undef VORTO_SCHEME
  !endif
!macroend
