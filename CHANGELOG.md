# Registro de cambios

Una entrada por versión publicada, la más reciente arriba. La completa el agente en cada `release/` (skill `cerrar-release`) y en cada `hotfix/` (skill `implementar-rama`).

Formato de cada entrada:

```
## vX.Y.Z — AAAA-MM-DD

Hito: <nombre del hito en docs/contexto/roadmap.md, o «hotfix»>

- Casos de uso: CU-xx <título>, …
- Decisiones nuevas: D-xx <título>, …
- Correcciones: <hotfixes o bugfixes relevantes>, …
```

## v0.2.0 — 2026-12-16

Hito: H2 · Resto de casos y caminos

- Casos de uso: CU-01 Procesar el turno de apertura, CU-02 Cerrar la sesión, CU-03 Procesar un
  turno de negociación (turno ≥ 2), CU-04 Aceptar `OPEN_ROUND` y arrancar la ronda, CU-05 Enviar
  `AGREEMENT_HELD`, CU-06 Aplicar `RESOLVE_HOLDS`, todos con los criterios que `roadmap.md`
  asigna a H2, y CU-07 Procesar la caducidad del plazo de reserva. Los siete quedan completos.
  Se levantan los límites de v0.1.0: `TOLERANT`, `maxRetries` distinto de 0 y `requestId` en
  `OPEN_ROUND`.
- Decisiones nuevas: D-136 Cadena numérica en los campos enteros, D-137 Valor normalizado que
  incumple R-13, D-138 Normalización de la oferta de un `ACCEPT`, D-139 Ronda de un `OPEN_ROUND`
  rechazado en el registro de peticiones, D-140 `INVALID_CONFIG` gana sobre `ROUND_CONFLICT`,
  D-141 Mayúsculas en los UUID de las peticiones del comprador, D-142 R-03 y R-07 en
  `envelope.type` se acumulan, D-143 R-10 solo con dígitos ASCII, D-144 Apagado del orquestador,
  D-145 Espera de los `CancelTask` al apagar.
- Correcciones: `bugfix/mejoras-varias-sesiones` (D-141, D-142), `bugfix/mejoras-pendientes`
  (índices de `esquema.sql`, D-143, D-144), `bugfix/espera-cancelaciones` (D-145) y mejoras de
  tests y documentación del revisor: `bugfix/ac-01-18-get-task`, `bugfix/ac-01-18-sondeo-reintento`,
  `bugfix/test-indices`, `bugfix/test-indices-mejoras`, `bugfix/test-recepcion-original`,
  `bugfix/en-curso-publico`, `bugfix/coordinador-errores`, `bugfix/test-comprador-entorno`,
  `bugfix/docstrings-ejecutor`.

## v0.1.0 — 2026-12-02

Hito: H1 · Negociación de punta a punta

- Casos de uso: CU-01 Procesar el turno de apertura, CU-02 Cerrar la sesión, CU-03 Procesar un
  turno de negociación (turno ≥ 2), CU-04 Aceptar `OPEN_ROUND` y arrancar la ronda, CU-05 Enviar
  `AGREEMENT_HELD`, CU-06 Aplicar `RESOLVE_HOLDS`. Todos en parte: solo los criterios que
  `roadmap.md` asigna a H1. El resto llega en H2.
- Decisiones nuevas (primera versión, todas): D-01 Reescritura en Python, D-02 Autocorrección
  solo estructural, D-03 Dominio, D-04 Orquestador sin estado en proceso, D-05 Modelo pull, D-06
  Un agente privado por empresa, D-07 Fallback único ABORTAR, D-08 Reintentos por turno, D-09
  Actos del protocolo, D-10 Ofertas completas, D-11 Modo de validación por sesión, D-12 Gestor de
  entorno y dependencias, D-13 Versión de Python, D-14 Tests, D-15 Lint y formato, D-16 Tipos,
  D-17 A2A 1.0 como base, D-18 Protocolo como extensión A2A obligatoria, D-19 Sobre en metadata,
  cuerpo en Part data, D-20 Una Task por turno, D-21 Familias de mensaje: actos y control, D-22 La
  autocorrección solo actúa sobre objetos ya interpretados, D-23 Respuestas no corregibles van a
  reintento, D-24 Turno en modo bloqueante, D-25 Extensión obligatoria para iniciar sesión, D-26
  Fallo de coherencia entre sobre y cuerpo: manda el cuerpo, D-27 URI de la extensión, D-28 El
  agente repite sesión y turno, D-29 Nombres de campo en inglés y camelCase, D-30 Identificador de
  empresa en la configuración de la sesión, D-31 El sobre solo se corrige con datos del estado o
  normalización, D-32 Actos del protocolo (en inglés), D-33 Contador de turnos único por sesión,
  D-34 Campos no definidos, D-35 Un producto por sesión, D-36 Términos fijados por la sesión y
  negociados, D-37 Precio como número interpretado como decimal exacto, D-38 La oferta no incluye
  importe total, D-39 Criterio de corrección de la oferta, D-40 Configuración de la sesión en
  documento propio, D-41 Apertura y papeles en la configuración de la sesión, D-42 ACCEPT sin
  campos, D-43 WITHDRAW con motivo opcional, D-44 PROPOSE y COUNTEROFFER se distinguen por el
  turno, D-45 Ofertas repetidas permitidas, D-46 TURN_REQUEST autosuficiente, D-47 Actos
  permitidos explícitos, D-48 Motivo del reintento al agente, D-49 SESSION_CLOSE no espera acto,
  D-50 Catálogo de códigos de fallo, D-51 Máximo de reintentos por turno, D-52 Tiempo máximo por
  turno, D-53 Motivo de aborto con último fallo, D-54 Máximo de turnos y resultado NO_AGREEMENT,
  D-55 SESSION_CLOSE en el caso de uso de cierre, D-56 Máximo de turnos por defecto, D-57 El último
  turno termina sin respuesta, D-58 Turno con sondeo, D-59 Intervalo de sondeo, D-60 Estados de la
  Task no previstos en D-23, D-61 Elección de `lastFailure`, D-62 Respuesta con Message en lugar de
  Task, D-63 Control de concurrencia del estado, D-64 Envío de `SESSION_CLOSE`, D-65 Duración del
  arrendamiento, D-66 `messageId` persistido, D-67 Generación de `sessionId`, D-68 Task
  desaparecida durante el sondeo, D-69 Almacén del estado: PostgreSQL, D-70 Registro de envíos de
  cierre, D-71 Respuesta de error A2A a `SendMessage`, D-72 El encaje del cuerpo se evalúa antes
  de validarlo, D-73 `ACCEPT` con la oferta vigente repetida, D-74 `reason` con tipo incorrecto,
  D-75 Ámbito: compradores particulares o negocios, D-76 Petición compuesta, D-77 Acuerdos
  provisionales hasta cerrar el paquete, D-78 Presupuesto inviable, D-79 Alcance de la nueva ronda,
  D-80 Coordinación en el agente comprador, D-81 Cálculo de la corrección aproximada, D-82
  `SESSION_CLOSE` con las últimas ofertas, D-83 Agrupación de sesiones por petición, D-84 Estado
  `HELD` para acuerdos provisionales, D-85 Mensaje `AGREEMENT_HELD`, D-86 Plazo de reserva, D-87 El
  orquestador es servidor A2A del coordinador, D-88 Peticiones `OPEN_ROUND` y `RESOLVE_HOLDS`, D-89
  Peticiones del comprador no válidas, D-90 Estructura y nombres de la configuración, D-91 Valores
  por defecto globales y valores efectivos guardados, D-92 Nombres de campos, tipos de contenido y
  código `INVALID_REQUEST`, D-93 Sobre y alcance de las peticiones del comprador, D-94 El resultado
  de `OPEN_ROUND` espera a la comprobación de AgentCards, D-95 Envíos de `AGREEMENT_HELD`
  pendientes al salir de `HELD`, D-96 `RESOLVE_HOLDS` sin arrendamiento, D-97 Tasks de las
  peticiones del comprador en PostgreSQL, D-98 `OPEN_ROUND` duplicado, D-99 Comprobación de
  AgentCards, D-100 Ronda nueva con trabajo pendiente: `ROUND_CONFLICT`, D-101 Rechazos completos
  y competencia entre rondas, D-102 `sender` distinto del comprador en `OPEN_ROUND`, D-103 Message
  sin forma de petición: `INVALID_MESSAGE`, D-104 Sobre del resultado de una petición, D-105
  Partida ya confirmada en `ROUND_CONFLICT`, D-106 Rechazo sin sobre cuando no se puede leer
  `type`, D-107 Plazo vencido con envíos de `AGREEMENT_HELD` pendientes, D-108 Liberar el
  arrendamiento al terminar los envíos de `AGREEMENT_HELD`, D-109 `RESOLVE_HOLDS` duplicado, D-110
  Task de `RESOLVE_HOLDS` creada en estado final, D-111 Plazo vencido sin procesar en
  `RESOLVE_HOLDS`, D-112 `NOT_HELD` sin estado de la sesión, D-113 `NOT_AUTHORIZED` sin caso
  propio en `RESOLVE_HOLDS`, D-114 `sessionId` repetido en una misma lista, D-115 Arranque del
  cierre tras `RESOLVE_HOLDS`, D-116 Rutas de `INVALID_REQUEST`, D-117 Sin comprobación de
  sesiones si el `requestId` falla, D-118 Ronda de `RESOLVE_HOLDS` en el registro de peticiones,
  D-119 Una sola búsqueda de sesiones con trabajo pendiente, D-120 Periodo de la búsqueda, D-121
  Caducidad en una sola transacción que toma el arrendamiento, D-122 Arranque del cierre tras la
  caducidad, D-123 `autocorreccion.md` como fuente única, con prefijo `R-xx`, D-124 Python 3.14
  confirmada, D-125 PostgreSQL 18.6 y psycopg, D-126 Tabla y TaskStore propios para las Tasks,
  D-127 `RequestHandler` propio para las peticiones del comprador, D-128 Autenticación bearer del
  coordinador, D-129 Orígenes permitidos para `agentCardUrl`, D-130 Cliente JSON-RPC propio hacia
  los agentes, D-131 URL de servicio de los agentes, D-132 Enteros con parte decimal nula, D-133
  Enteros demasiado grandes, D-134 Sin comprobaciones del comprador si el `sender` falla, D-135
  `INVALID_REQUEST` gana sobre `NOT_HELD`.
- Correcciones: ninguna.
