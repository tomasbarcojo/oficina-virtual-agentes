# Oficina virtual para Claude Code y Codex

Panel local para ver el trabajo de tus agentes en un plano interactivo. Cada oficina se vincula a una carpeta de proyecto. El repositorio incluye código, recursos de interfaz y pruebas con datos ficticios.

## Vista de la oficina

Capturas con un proyecto y sesiones de demostración.

![Plano isométrico con los agentes, la actividad en vivo y las decisiones pendientes](docs/images/plano-de-trabajo.png)

![Chat de una sesión con una consulta pendiente y el campo para responder](docs/images/chat-y-consulta.png)

## Abrir en macOS

1. Cloná este repositorio y hacé doble clic en `start.command`.
2. Elegí **Claude Code** o **Codex** y la carpeta de tu proyecto.
3. En la oficina, usá **Iniciar orquestador** para abrir el PM. También podés consultar las sesiones detectadas del proyecto.

Si preferís la terminal:

```sh
./start.command --engine claude "/ruta/a/mi-proyecto"
./start.command --engine codex "/ruta/a/mi-proyecto"
```

El ejecutable verifica Python 3.10+, tmux, la CLI del motor elegido y su sesión de usuario. Si falta algo, muestra cómo instalarlo o iniciar sesión. Con Codex podés autenticarte con tu cuenta de ChatGPT mediante `codex login`. La app de ChatGPT no es un requisito. El navegador se abre en localhost. Usá `--no-open` para levantar el servidor sin abrir el navegador.

## Motores

- **Claude Code** incluye Agent Teams, clasificación de delegaciones, agentes independientes, permisos compatibles, envío por tmux o Terminal y comandos para abrir sesiones.
- **Codex** usa el App Server de Codex CLI. Incluye un PM propio, tarjetas de sesiones y subagentes que Codex registra, historial, envío a conversaciones principales, permisos compatibles de comandos y ediciones, y comandos para retomar las conversaciones. La delegación usa las herramientas nativas que estén disponibles en Codex. El clasificador obligatorio y sus registros de elección son específicos del modo Claude. Las sesiones externas pueden verse cuando su historial está registrado, y la oficina recibe permisos solo de los turnos que controla su App Server.
- Ambos modos incluyen el TO-DO, el aviso al PM, el plano y adjuntos locales enviados como rutas para que el agente los lea con sus herramientas.

Los datos de la oficina se guardan localmente en `~/.local/share/oficina-claude/`, separados por proyecto y motor. La oficina usa las sesiones y credenciales que ya administra la CLI elegida. La ruta del proyecto, las respuestas del TO-DO y los archivos adjuntos pertenecen al equipo que ejecuta la oficina.

## Desarrollo

```sh
python3 -B oficina-virtual/test_office_v2.py
node --check oficina-virtual/office.js
node --check oficina-virtual/office-map.js
```

`OFFICE_PORT` permite elegir otro puerto si el asignado está ocupado. `OFFICE_DATA` y `OFFICE_TMUX_SOCKET` permiten aislar un entorno de prueba. El servidor escucha en `127.0.0.1`.
