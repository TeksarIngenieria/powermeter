# Monitoreo Powermeter · Teksar

Argenplug Energy Studio en línea (GitHub Pages) con los datos del medidor Powermeter de
**Argplugs producción** (St Brendans · Consumo Total, medidor 2669), descargados automáticamente
de Powermate cada 15 minutos. Mismo motor y gráficos que el Energy Studio v3.0 (KPIs, semáforo,
plan de acción, simulador de factura y tablas), pero sin subir Excel: lee las mediciones de 5 min
del pipeline. No incluye el Lector de facturas con IA (necesitaría una clave de API, que en una
página pública quedaría expuesta).

```
index.html                     Energy Studio (lee data.json e historico/mediciones.json)
vista.json                     opcional: qué tarjetas, gráficos y solapas se ocultan por defecto
                               (se genera desde "Personalizar vista" → Descargar vista.json)
data.json                      resumen: estado del medidor, tiempo real, energía mensual, proyección
generar_datos_powermeter.py    descarga de la API y armado de data.json + histórico
powermeter_config.json         medidor, ruta de login y URLs de los endpoints
historico/                     histórico propio: mediciones_AAAA-MM.csv (P, Q, V, I por fase cada 5 min),
                               mediciones.json (últimos 31 días, lo lee la página) y diario.csv
.github/workflows/powermeter.yml   corre el script cada 15 minutos y commitea los cambios
```

## Puesta en marcha

1. **Repo.** Crear `teksaringenieria/powermeter` y subir todo el contenido de esta carpeta
   (incluida `.github/`).

2. **Secrets.** Settings → Secrets and variables → Actions → New repository secret:
   - `POWERMETER_EMAIL`
   - `POWERMETER_PASSWORD`

3. **Endpoints.** Ya están cargados en `powermeter_config.json` y probados contra la API
   (nodo 26780, medidor 2669). Usan rangos relativos (últimos 7 días, este mes, este año),
   así que no hay que tocarlos. Para sumar otro medidor, se cambia `filter=` por su nodo.

4. **Login.** Confirmado el 17/12/2026: Powermate inicia sesión con `POST /auth/login/`
   mandando `{"email", "password"}` y devuelve tokens JWT de ~15 minutos. El script hace login
   en cada corrida, así que no necesita renovar tokens. Si un día cambia, el log del workflow
   muestra "Login rechazado" con la ruta que probó.

5. **Pages.** Settings → Pages → Deploy from a branch → `main` / root.
   Queda en `https://teksaringenieria.github.io/powermeter/`.

6. **Primera corrida.** Actions → *Datos Powermeter* → Run workflow. El log dice qué endpoint
   respondió y cuál no. Si alguno falla, el resto se actualiza igual y ese bloque conserva
   el dato anterior.

## Probar en la compu

```bash
export POWERMETER_EMAIL=... POWERMETER_PASSWORD=...
python generar_datos_powermeter.py --guardar-crudos crudos/   # descarga y guarda las respuestas
python generar_datos_powermeter.py --desde-archivos crudos/   # rearma data.json sin llamar a la API
python -m http.server 8000                                    # abrir http://localhost:8000
```

## Notas

- El plan Inicial de Powermate guarda 7 días de datos instantáneos. El workflow va acumulando
  las mediciones de 5 min en `historico/mediciones_AAAA-MM.csv` (≈ 0,8 MB por mes), así que el
  histórico fino arranca el día que se pone en marcha. La página analiza hasta 30 días.
- La tarifa elegida en el simulador queda guardada en el navegador de cada persona.
- Si el repo es público, `data.json` y `historico/` también lo son. Para datos de clientes
  conviene un repo privado (Pages en repo privado necesita plan pago de GitHub) o aceptar
  que el link sea público.
- Logos: en `index.html`, pegar el data URI base64 en `LOGO_ICONO` / `LOGO_TEXTO`
  (los mismos del cotizador). Vacíos, se muestra la palabra "teksar" en Montserrat.
- La API es privada y no documentada: si Powermate cambia algo, el log del workflow lo muestra
  y la página pasa a "Datos desactualizados" a las 3 horas sin actualizar.
