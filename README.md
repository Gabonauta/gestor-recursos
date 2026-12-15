# Goal · Gestor de ingresos y gastos

Aplicación de finanzas personales en español y USD. Permite crear una cuenta, registrar, editar y eliminar ingresos y gastos, filtrar por mes y tipo, y consultar los totales del período.

## Arquitectura

- **Frontend**: HTML/CSS y Python con PyScript, publicable como archivos estáticos en GitHub Pages.
- **Backend**: Python/FastAPI, desplegado en un servicio que ejecute Python (GitHub Pages no ejecuta servidores).
- **Datos y autenticación**: Supabase PostgreSQL y Auth. La API reenvía el token del usuario; RLS limita todas las operaciones a sus propios registros.
- El cliente HTTP, la autenticación, el repositorio y la interfaz tienen responsabilidades separadas. La API depende de una abstracción de repositorio, que facilita su sustitución y prueba.

## 1. Supabase

Crea un proyecto y ejecuta `supabase/schema.sql` una sola vez desde el editor SQL. Habilita el inicio con correo y contraseña. Configura en Auth las URL públicas de la aplicación para confirmación de correo. Toma la URL del proyecto y la clave **publishable** (o anon antigua). Nunca uses una clave secret/service_role en el frontend ni en este backend. Las políticas RLS son obligatorias.

## 2. API Python

Requiere Python 3.10 o superior. Desde `backend`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SUPABASE_URL='https://TU-PROYECTO.supabase.co'
export SUPABASE_PUBLISHABLE_KEY='TU_CLAVE_PUBLICA'
export ALLOWED_ORIGINS='http://localhost:8000,https://TU-USUARIO.github.io'
uvicorn main:app --host 0.0.0.0 --port 8001
```

En producción aloja este servidor en un servicio Python con HTTPS y define esas variables de entorno. Sustituye el origen de ejemplo por el origen real del frontend. No uses `*` como origen ni claves privilegiadas.

## 3. Frontend

Edita `frontend/config.json`, con la URL y clave pública de Supabase y la URL HTTPS del backend, sin barra final. Estas configuraciones se publican en el navegador; solo se admiten valores públicos.

```json
{"supabase_url":"https://TU-PROYECTO.supabase.co","supabase_publishable_key":"TU_CLAVE_PUBLICA","api_url":"https://TU-API.example.com"}
```

Para probar localmente, desde `frontend` ejecuta `python3 -m http.server 8000`, abre `http://localhost:8000` e inicia la API. PyScript y sus recursos se descargan de internet. La sesión se mantiene en la pestaña actual; al expirar inicia sesión de nuevo.

## 4. GitHub Pages

Sube el proyecto a la rama `main` de un repositorio. En **Settings → Pages → Build and deployment**, selecciona **GitHub Actions**. El workflow incluido publica `frontend` en cada push. Configura además en Supabase Auth la URL resultante y en el backend el origen correspondiente. El frontend no funcionará hasta configurar tanto Supabase como la API pública.

## Estructura

`frontend/app.py`: interfaz y cliente; `backend/main.py`: API y repositorio; `supabase/schema.sql`: tabla y políticas; `.github/workflows/pages.yml`: publicación.

API desplegada en Render: https://gestor-recursos.onrender.com/health

### Notificaciones de espacios compartidos

Antes de publicar el frontend de notificaciones, aplica
`supabase/migrations/20261209_movement_notifications.sql` en Supabase, después
de las migraciones anteriores de espacios, objetivos y presupuesto. No se
requieren cambios en Render. Solo las inserciones posteriores a la migración
en espacios compartidos generan avisos. Los miembros actuales (incluidos los
lectores) tienen acceso al historial de su espacio y cada uno conserva su
propio estado de lectura. No se crean avisos para movimientos personales.

### Avisos del sistema (Web Push)

El aviso **Activar avisos** solicita permiso únicamente al pulsarlo. Cada
dispositivo y cuenta activa o desactiva sus avisos desde la campana. Cerrar Goal
mantiene la suscripción; cerrar sesión intenta retirar la suscripción local y
del servidor. La campana sigue funcionando sin configurar Web Push.

El aviso del teléfono es genérico (sin espacio, importe, descripción ni
nombres). Al tocarlo, Goal abre el movimiento después de validar la sesión y
los permisos del espacio, incluso si tiene que pedir iniciar sesión. Un
movimiento personal no entra en la cola. Android y los permisos del navegador
pueden bloquear el aviso.

**Activación en un entorno:**

1. Aplica la migración `20261209173000_goal_web_push.sql` después de la de
   notificaciones. La migración no activa cron ni envía mensajes por sí sola.
2. Aplica también `20261209173500_goal_push_vault.sql` si vas a gestionar los secretos del envío con Vault. Genera una pareja de claves VAPID con una herramienta de confianza en un
   entorno privado. Configura como secretos de la Edge Function
   `GOAL_PUSH_VAPID_PRIVATE`, `GOAL_PUSH_VAPID_PUBLIC`,
   `GOAL_PUSH_VAPID_SUBJECT` (contacto en formato `mailto:`) y
   `GOAL_PUSH_DISPATCH_SECRET` (secreto aleatorio de alta entropía). Nunca
   subas la clave privada ni el secreto de envío al repositorio o al frontend.
   Despliega `goal-push` con el archivo `supabase/config.toml`: la función
   verifica su secreto dedicado y sus RPC internos requieren `service_role`.
3. En Vault, registra `goal_push_url` (la URL HTTPS de esa función) y
   `goal_push_dispatch_secret` (el mismo secreto de envío). Habilita
   `pg_cron` y `pg_net` y ejecuta `supabase/deploy/enable_goal_push.sql`.
   El cron revisa la cola cada minuto y solo llama a la Edge Function si hay
   trabajo. Si no usas variables de entorno para la función, registra también
   en Vault `goal_push_vapid_subject`, `goal_push_vapid_public` y
   `goal_push_vapid_private`; en ese modo el secreto de despacho debe tener
   64 caracteres hexadecimales aleatorios. La función solo consulta estos
   valores mediante un RPC limitado al rol de servidor.
   Cada solicitud procesa hasta 20 destinos; una suscripción fallida
   tiene hasta 4 intentos y una caducada se desactiva.
4. Agrega **solo** la clave VAPID pública como `web_push_vapid_public_key`
   en `frontend/config.json`, publica el frontend y prueba con dos cuentas en
   un espacio de prueba. Comprueba el caso con Goal cerrada, la pantalla
   bloqueada, el permiso denegado y que un gasto en un espacio distinto no
   llegue a la otra cuenta. Confirma también que tocar el aviso inicia sesión
   si corresponde y abre el movimiento correcto.

Este flujo no requiere contratar un proveedor de notificaciones aparte ni
cambios en Render. El cron puede producir como máximo 44.640 invocaciones de
la función en un mes de 31 días (una por minuto con trabajo), además del uso
habitual de la organización. Revisa los límites de Supabase antes de activar
el servicio. Para suspender el envío, ejecuta
`select cron.unschedule('goal-web-push');`; el historial de la campana permanece
disponible.

### Tarjetas y avisos de corte

- En **Tarjetas**, registra el nombre, el cupo en USD y el día mensual de corte.
  El cupo se compara con el total de gastos marcados en el período seleccionado,
  no con el saldo bancario. Los gastos siguen contando normalmente en el presupuesto.
- En un **Gasto**, marca **Gasto con tarjeta** y elige una tarjeta del mismo espacio.
  Un día de corte que no existe en un mes se ajusta al último día de ese mes.
- El aviso se crea tres días antes del corte, desde las 09:00 (Ecuador continental).
  Aparece en la campana de la cuenta que registró la tarjeta y se envía a sus
  dispositivos con Web Push habilitado. No se comparte ese aviso con otras cuentas.
- Para publicar esta función, aplica la migración `20261215131625_goal_credit_cards.sql`
  en Supabase antes de publicar el frontend. Actualiza también `goal-push` para
  distinguir el aviso de corte en Android. Se reutilizan la cola y la suscripción
  existentes; no se necesitan claves nuevas.
