# Circadian Pro 0.21.33

## English

The Home Assistant integration page now shows your lighting profiles without a redundant empty **Circadian Pro** row. Open the full list from the configuration button at the top or the sidebar. Each profile's settings button still opens that profile.

- The empty sidebar entry stays until a profile loads successfully. Customized, linked and ambiguous entries are left alone.
- Disabling or deleting the last enabled profile restores a removable sidebar entry so the panel survives a restart. Turning off a switch has no effect on the list.
- Only the temporary entry gets a new ID when recreated. Use `/circadian-pro-calibration` for bookmarks. Profile IDs, calibrations, switch identities and saved settings are preserved.
- Fixes duplicate cleanup of startup listeners and a startup stall when the last YAML profile is removed. Uses Home Assistant's current solar observer helper.

Restart Home Assistant Core after updating. To uninstall, remove the profiles and then the remaining empty sidebar entry. To roll back, reinstall 0.21.32 and restart. The previous version will show the extra entry again.

## Español

La página de la integración muestra los perfiles de iluminación sin la tarjeta vacía de **Circadian Pro**. Puedes abrir la lista desde **Configuración de Circadian Pro** o desde la barra lateral. La rueda de cada perfil sigue abriendo sus ajustes.

- La entrada auxiliar se mantiene hasta que un perfil carga correctamente. Se conservan las entradas personalizadas, las que tienen elementos vinculados y las que no se pueden identificar con certeza.
- Si desactivas o eliminas la última entrada de perfil habilitada, vuelve a aparecer una tarjeta auxiliar que mantiene el acceso al panel tras reiniciar. Apagar un interruptor no cambia la lista.
- Solo la entrada auxiliar recibe un identificador nuevo al volver a crearse. Para los favoritos, usa `/circadian-pro-calibration`. Los perfiles conservan sus identificadores, calibraciones, interruptores y ajustes.
- Se corrige un error al cancelar avisos de arranque y un bloqueo al retirar el último perfil de YAML. El cálculo solar utiliza la función actual de Home Assistant.

Reinicia Home Assistant Core después de actualizar. Para desinstalar, elimina los perfiles y después la entrada auxiliar que queda. Si vuelves a la 0.21.32, reinicia y verás de nuevo la tarjeta adicional.
