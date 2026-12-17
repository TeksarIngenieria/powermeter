# Monitoreo Powermeter · Teksar

Página propia (GitHub Pages) con los datos del medidor Powermeter de **Argplugs producción**
(St Brendans · Consumo Total, medidor 2669), descargados automáticamente de Powermate.

```
index.html                     dashboard (lee data.json)
data.json                      lo genera el script; viene con un snapshot real del 17/12/2026
generar_datos_powermeter.py    descarga de la API y armado de data.json + histórico
powermeter_config.json         medidor, ruta de login y URLs de los endpoints
historico/                     histórico propio (potencia cada 5 min y resumen diario)
.github/workflows/powermeter.yml   corre el script cada hora y commitea los cambios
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
  la potencia de 5 min en `historico/potencia_AAAA-MM.csv` (≈ 0,3 MB por mes), así que el
  histórico fino arranca el día que se pone en marcha.
- Si el repo es público, `data.json` y `historico/` también lo son. Para datos de clientes
  conviene un repo privado (Pages en repo privado necesita plan pago de GitHub) o aceptar
  que el link sea público.
- Logos: en `index.html`, pegar el data URI base64 en `LOGO_ICONO` / `LOGO_TEXTO`
  (los mismos del cotizador). Vacíos, se muestra la palabra "teksar" en Montserrat.
- La API es privada y no documentada: si Powermate cambia algo, el log del workflow lo muestra
  y la página pasa a "Datos desactualizados" a las 3 horas sin actualizar.
