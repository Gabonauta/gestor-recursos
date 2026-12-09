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
