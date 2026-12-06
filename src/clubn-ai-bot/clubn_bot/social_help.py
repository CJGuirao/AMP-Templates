"""Step-by-step guides for a person to (re)connect a social network.

When a network can't be posted because it isn't connected or its keys stopped working, the bot posts a
second message under the error with the matching guide below. Only problems a person must fix get a guide:
a text that is too long or a missing picture does not.
"""
from __future__ import annotations

import re

AMP = ("En el panel de AMP: abre la instancia **FulgenBot** > **Configuration** > **Club Ñ Web** > "
       "pestaña **Social posting**")
RESTART = "Pulsa **Restart** en FulgenBot (arriba en AMP) y espera a que diga *Running*."
CHECK = "En Discord escribe `/redes-estado`: {what}"

GUIDES: dict[str, list[str]] = {
    "meta": [  # Facebook and Instagram share one token: a System User token, which never expires
        "Abre <https://business.facebook.com/settings> con tu Facebook y, arriba a la izquierda, elige el "
        "portfolio **Clubenye**.",
        "En el menú: **Users** (Usuarios) > **System users** (Usuarios del sistema). Si ya hay uno llamado "
        "**FulgenBot**, haz clic en él y salta al paso 5.",
        "Pulsa **Add** (Añadir), nombre `FulgenBot`, rol **Admin**, y **Create system user**.",
        "Con **FulgenBot** seleccionado: **Assign assets** (Asignar activos) > **Pages** > la Página del Club > "
        "activa **Full control** > **Save**. Repite con **Apps** > **FulgenBot** > **Full control**.",
        "Pulsa **Generate new token** (Generar identificador). App: **FulgenBot**. Caducidad (*Token expiration*): "
        "**Never** (Nunca).",
        "Marca estos permisos: `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, "
        "`instagram_basic`, `instagram_content_publish`, `business_management`. Pulsa **Generate token** y "
        "copia el token (solo se ve una vez).",
        AMP + " y pega el token en **Meta Page Token** (borra el anterior). Pulsa fuera del campo para que se guarde.",
        RESTART,
        CHECK.format(what="la línea **Meta** debe decir *no caduca*. Después vuelve a pulsar ✅ en la tarjeta."),
    ],
    "threads": [
        "Abre <https://developers.facebook.com/apps> y entra en la app de **Threads** del Club. Si no existe: "
        "**Create app** > caso de uso **Access the Threads API** > añade `threads_basic` y `threads_content_publish`; "
        "luego en **App roles** añade la cuenta de Threads del Club como *Threads Tester* y acepta la invitación "
        "en Threads (Ajustes > Cuenta > Permisos de sitios web).",
        "Ve a **Use cases** > **Access the Threads API** > **Settings**.",
        "En **User Token Generator**, pulsa **Generate Access Token** junto a la cuenta de Threads del Club, "
        "acepta y copia el token.",
        AMP + " y pega el token en **Threads Token**.",
        RESTART,
        CHECK.format(what="**Threads** debe decir *API oficial*. El bot lo renueva solo cada semana."),
    ],
    "bluesky": [
        "Entra en <https://bsky.app> con la cuenta del Club.",
        "Ve a **Ajustes** > **Privacidad y seguridad** > **Contraseñas de app** > **Añadir contraseña de app**.",
        "Ponle de nombre `FulgenBot` y copia la contraseña (es tipo `xxxx-xxxx-xxxx-xxxx`). No es la contraseña "
        "normal de la cuenta.",
        AMP + ": en **Bluesky Handle** pon el usuario sin @ (por ejemplo `clubenye.bsky.social`) y en "
        "**Bluesky App Password** pega esa contraseña.",
        RESTART,
        CHECK.format(what="**Bluesky** debe decir *API oficial*."),
    ],
    "x": [
        "Abre <https://console.x.com> con la cuenta de X del Club y entra en su app.",
        "Si el error habla de saldo o créditos: ve a **Billing** y añade crédito. Con eso basta, salta al último paso.",
        "Ve a **Keys and tokens**. En **Access Token and Secret** pulsa **Regenerate** y copia los dos valores "
        "(X solo los enseña una vez).",
        AMP + " y pega **X Access Token** y **X Access Token Secret**. Si también regeneraste la *API Key*, "
        "pega **X API Key** y **X API Key Secret**.",
        RESTART,
        CHECK.format(what="**X** debe decir *API oficial*. Después vuelve a pulsar ✅ en la tarjeta."),
    ],
    "tiktok": [
        "TikTok aún no permite publicar solo: copia el texto de la tarjeta y publícalo a mano en la app de TikTok.",
        "Si ya tenéis las claves de TikTok y el error dice que falta vincular la cuenta: en Discord escribe "
        "`/redes-tiktok`, abre el enlace con la cuenta de TikTok del Club y pulsa **Autorizar**.",
        "Copia la dirección completa a la que te lleva TikTok y escribe `/redes-tiktok enlace:` pegándola detrás.",
        CHECK.format(what="**TikTok** debe decir *API oficial*."),
    ],
}
GUIDES["facebook"] = GUIDES["instagram"] = GUIDES["meta"]
TITLE = {"meta": "Facebook e Instagram", "facebook": "Facebook e Instagram", "instagram": "Facebook e Instagram",
         "threads": "Threads", "bluesky": "Bluesky", "x": "X", "tiktok": "TikTok"}

# Errors a person must fix (credentials, permissions, billing), as opposed to content problems.
_HUMAN = re.compile(r"HTTP 40[13]\b|oauth|token|expired|caduc|session|password|identifier|credential|"
                    r"permission|permiso|not authori[sz]ed|unauthori[sz]ed|forbidden|credits?\b|billing|"
                    r"\b190\b|vincula|sin conexión", re.I)


def needs_human(result: dict) -> bool:
    """True when this publish result can only be fixed by a person reconnecting the network."""
    if not result or result.get("ok"):
        return False
    if result.get("route") == "manual":
        return True
    return bool(_HUMAN.search(result.get("detail") or ""))


def guide(net: str) -> str:
    steps = GUIDES[net]
    return f"**🛠️ Cómo arreglar {TITLE[net]}**\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))


def guides_for(nets: list[str]) -> list[str]:
    """One message per guide (Facebook and Instagram share one), each under Discord's 2000 characters."""
    out, seen = [], set()
    for n in nets:
        if n in GUIDES and id(GUIDES[n]) not in seen:
            seen.add(id(GUIDES[n]))
            out.append(guide(n)[:1990])
    return out
