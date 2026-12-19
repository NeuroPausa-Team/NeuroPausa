<p align="center">
  <img src="frontend/shared/assets/images/LogoNeuroGitHub.png" width="180" alt="Logo principal de NeuroPausa">
</p>
# NeuroPausa

## Descripción del Proyecto
NeuroPausa es una solución digital enfocada en el bienestar integral de mujeres durante la menopausia. La plataforma ofrece información confiable, recursos especializados y herramientas de acompañamiento para mejorar la calidad de vida de sus usuarias.

Nuestra startup se enfoca en el desarrollo y lanzamiento de NeuroPausa, una aplicación móvil diseñada como soporte cognitivo-emocional para mujeres en etapa de menopausia.

La iniciativa nace con el propósito de ofrecer una solución digital de salud integral, centrada en el seguimiento diario de síntomas menopáusicos como:

- Estado de ánimo  
- Calidad del sueño  
- Concentración  
- Estrés  
- Fatiga mental  

A través del uso de inteligencia artificial, ejercicios de estimulación cognitiva basados en neuropsicología y un módulo de psicoeducación, buscamos fortalecer a las usuarias y facilitar el trabajo de los profesionales de la salud mediante un panel de control avanzado con historial exportable.


## Segmento Objetivo

### Mujeres entre 45-60 años
Este segmento comprende a mujeres entre 45 y 60 años que experimentan la transición menopáusica, principalmente en zonas urbanas.

Son usuarias clave porque buscan mantener su calidad de vida y autonomía frente a síntomas como:

- Lagunas mentales  
- Estrés  
- Cambios de humor  
- Fatiga emocional  

Su principal necesidad no es únicamente recibir información teórica, sino contar con herramientas privadas y accesibles que les permitan recuperar el control de su bienestar diario.

---

### Médicos ginecólogos y psicólogos
Este segmento comprende a:

- Ginecólogos  
- Endocrinólogos  
- Psicólogos clínicos  
- Terapeutas  

Estos profesionales acompañan a mujeres durante la etapa de climaterio.

Su principal necesidad es contar con información estructurada y reportes visuales confiables que permitan:

- Optimizar consultas  
- Mejorar diagnósticos  
- Brindar atención personalizada  

---

## Principales Características

NeuroPausa ofrece:

- Seguimiento diario de síntomas  
- Registro de estado emocional  
- Monitoreo del sueño  
- Ejercicios de estimulación cognitiva  
- Artículos de psicoeducación  
- Panel de control para profesionales  
- Reportes exportables  
- Interfaz accesible y amigable  

---

## Tecnologías Utilizadas

<p align="center">
  <img src="frontend/shared/assets/images/logoHTML5.png" width="64" alt="HTML5" />
  &nbsp;&nbsp;
  <img src="frontend/shared/assets/images/logoCSS.png" width="64" alt="CSS3" />
  &nbsp;&nbsp;
  <img src="frontend/shared/assets/images/logoJavascript.png" width="64" alt="JavaScript" />
  &nbsp;&nbsp;
  <img src="frontend/shared/assets/images/LogoGit1.png" width="64" alt="Git" />
  &nbsp;&nbsp;
  <img src="frontend/shared/assets/images/GitHub.png" width="64" alt="GitHub" />
</p>

- HTML5
- CSS3
- JavaScript
- Python / Flask
- PostgreSQL (Supabase)
- Git y GitHub

El proyecto utiliza las siguientes ramas principales:

- `main` → rama principal de producción
- `develop` → rama de desarrollo e integración
- `gh-pages` → rama de despliegue para GitHub Pages

---

## Arquitectura y Estructura del Proyecto (DDD)

El frontend está organizado por **Bounded Contexts (Domain-Driven Design)**:

- `frontend/landingpage/`: Dominio público y de marketing.
  - `presentation/pages/`: `index.html`, `proposito.html`, `funciones.html`, `recursos.html`, `biblioteca.html`, `cita.html`, `contacto.html`, `privacidad.html`, `terminos.html`.
  - `presentation/styles/`: `styles.css`, `responsive.css`, `cita.css`.
  - `application/scripts/`: `main.js`.
- `frontend/auth/`: Dominio de identidad y acceso (`login.html`, `register.html`, `recuperar.html`, `onboarding.html` y sus estilos).
- `frontend/dashboard/`: Dominio de la aplicación privada de la paciente (`dashboard.html`, `diario.html`, `salud.html`, `especialistas.html`, `perfil.html` y sus estilos).
- `frontend/shared/assets/images/`: Kernel compartido de recursos gráficos.
- `backend/`: API REST en Flask (`app.py`), conexión PostgreSQL/Supabase (`database/conexion.py`) y correos transaccionales con Brevo.

## Configuración y Ejecución Local

1. Instalar dependencias del backend:
   ```bash
   pip install -r backend/requirements.txt
   ```
2. Configurar `backend/.env` con `DATABASE_URL` (Supabase), `SECRET_KEY` y `BREVO_API_KEY`.
3. Probar la conexión a la base de datos:
   ```bash
   python backend/test_conexion.py
   ```
4. Iniciar el servidor Flask:
   ```bash
   python backend/app.py
   ```
