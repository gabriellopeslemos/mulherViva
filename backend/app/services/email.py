import base64
import html
import logging
from datetime import date, time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from ..config import get_settings

logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"

# Imagens enviadas como anexo inline (cid:) para aparecerem em qualquer
# ambiente, sem depender de onde o site está hospedado.
EMAIL_ASSETS_DIR = Path(__file__).resolve().parents[1] / "email_assets"
LOGO_CID = "logo-mark"
MAP_CID = "clinic-map"
_INLINE_ASSETS = {LOGO_CID: "logo-mark.png", MAP_CID: "email-map.jpg"}

WEEKDAYS_PT = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]
MONTHS_PT = [
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
]

MODALITY_LABELS = {
    "online": "Online (videoconferência)",
    "presencial": "Presencial",
    "presencial_bsb": "Presencial — Brasília",
    "presencial_rj": "Presencial — Rio de Janeiro",
}


def format_date_pt(d: date) -> str:
    return f"{WEEKDAYS_PT[d.weekday()]}, {d.day} de {MONTHS_PT[d.month - 1]} de {d.year}"


def format_time_pt(t: time) -> str:
    return t.strftime("%H:%M")


def modality_label(modality: str) -> str:
    return MODALITY_LABELS.get(modality, modality)


# E-mail palette — hex equivalents of the site tokens in
# src/index.css (email clients support neither CSS variables nor color-mix()).
_C_PLUM = "#5e2f52"  # --palette-1
_C_PLUM_DEEP = "#502846"  # --palette-1 mixed toward black (hero band gradient)
_C_ACCENT = "#7a3e6a"  # --palette-2 / --accent
_C_ROSE = "#9a4067"  # --palette-3 / --gold
_C_PINK = "#e498b4"  # --palette-4
_C_BLUSH = "#f3cbd3"  # --palette-5
_C_BG = "#fdf6f7"  # --bg
_C_SURFACE = "#fffdfd"  # --surface
_C_SURFACE_SOFT = "#fbeff2"  # --surface-soft
_C_LINE = "#f6dbe5"  # --line
_C_TEXT_STRONG = "#3d1f35"  # --text-strong
_C_TEXT_SOFT = "#764e6c"  # --text-soft
_C_TEXT_MUTED = "#8b6982"  # --text-muted
_SERIF = "Lora, 'Palatino Linotype', Palatino, Georgia, serif"
_SANS = "Mulish, 'Segoe UI', Helvetica, Arial, sans-serif"


def _ticket_label(label: str) -> str:
    return (
        f'<p style="margin: 0; font-family: {_SANS}; font-size: 13px; line-height: 1.4; '
        f'color: {_C_TEXT_MUTED};">{label}</p>'
    )


def _ticket_divider() -> str:
    return f"""
                <tr>
                  <td class="tk-px" style="padding: 0 32px;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td style="border-top: 1px solid {_C_LINE}; font-size: 0; line-height: 0;">&nbsp;</td></tr></table>
                  </td>
                </tr>"""


def _ticket_button(label: str, url: str, primary: bool) -> str:
    """Bulletproof full-width button: padded link inside a colored cell (works in Outlook)."""
    bg = _C_PLUM if primary else _C_SURFACE
    fg = "#ffffff" if primary else _C_ACCENT
    border = _C_PLUM if primary else _C_PINK
    return f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                            <tr>
                              <td align="center" bgcolor="{bg}" style="background-color: {bg}; border: 1px solid {border}; border-radius: 14px;">
                                <a href="{html.escape(url)}" target="_blank" style="display: block; padding: 15px 12px; font-family: {_SANS}; font-size: 14px; font-weight: 700; line-height: 1; text-align: center; color: {fg}; text-decoration: none; border-radius: 14px;">{html.escape(label)}</a>
                              </td>
                            </tr>
                          </table>"""


def _ticket_perforation() -> str:
    """Dashed tear line between the ticket's tinted header and its body, with
    half-circle notches on both edges (like the booking ticket on the site)."""
    notch = (
        f"width: 12px; height: 24px; background-color: {_C_BG}; "
        f"border: 1px solid {_C_LINE}; font-size: 0; line-height: 0;"
    )
    return f"""
                <tr>
                  <td>
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                      <tr>
                        <td width="12" bgcolor="{_C_BG}" style="{notch} border-left: none; border-radius: 0 12px 12px 0;">&nbsp;</td>
                        <td>
                          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                            <tr><td height="12" bgcolor="{_C_SURFACE_SOFT}" style="height: 12px; background-color: {_C_SURFACE_SOFT}; font-size: 0; line-height: 0;">&nbsp;</td></tr>
                            <tr><td height="12" bgcolor="{_C_SURFACE}" style="height: 12px; background-color: {_C_SURFACE}; border-top: 2px dashed {_C_PINK}; font-size: 0; line-height: 0;">&nbsp;</td></tr>
                          </table>
                        </td>
                        <td width="12" bgcolor="{_C_BG}" style="{notch} border-right: none; border-radius: 12px 0 0 12px;">&nbsp;</td>
                      </tr>
                    </table>
                  </td>
                </tr>"""


def _ticket_map(clinic_address: str, map_image_url: str) -> str:
    """Static map (clickable, opens Google Maps) + address, closing the ticket."""
    address = clinic_address.strip()
    maps_url = html.escape("https://www.google.com/maps/search/?api=1&query=" + quote(address))
    place, _, rest = address.partition(",")
    if map_image_url:
        map_img = f"""
                <tr>
                  <td style="padding-top: 4px; font-size: 0; line-height: 0;">
                    <a href="{maps_url}" target="_blank" style="display: block; text-decoration: none;"><img src="{html.escape(map_image_url)}" width="600" alt="Mapa: {html.escape(address)}" style="display: block; width: 100%; max-width: 600px; height: auto; border: 0; border-top: 1px solid {_C_LINE}; border-bottom: 1px solid {_C_LINE};" /></a>
                  </td>
                </tr>"""
    else:
        map_img = _ticket_divider()
    rest_html = ""
    if rest.strip():
        rest_html = (
            f'<p style="margin: 4px 0 0; font-family: {_SANS}; font-size: 14px; line-height: 1.6; '
            f'color: {_C_TEXT_SOFT};">{html.escape(rest.strip())}</p>'
        )
    return f"""{map_img}
                <tr>
                  <td class="tk-px" align="center" style="padding: 20px 32px 26px; text-align: center;">
                    <a href="{maps_url}" target="_blank" style="font-family: {_SERIF}; font-size: 18px; font-weight: 600; line-height: 1.35; color: {_C_TEXT_STRONG}; text-decoration: none;">{html.escape(place.strip())}</a>
                    {rest_html}
                  </td>
                </tr>"""


PAYMENT_PIX_KEY = "61578176000110"
PAYMENT_PHONE_LABEL = "21 98865-2027"
PAYMENT_PROOF_MESSAGE = "Olá! Segue o comprovante de pagamento da minha consulta."


def _payment_row(icon: str, label: str, value_html: str, last: bool = False) -> str:
    border = "" if last else f" border-bottom: 1px solid {_C_LINE};"
    return f"""<tr>
                          <td width="40" valign="middle" style="width: 40px; padding: 14px 0;{border}">
                            <table role="presentation" width="32" cellpadding="0" cellspacing="0" border="0"><tr>
                              <td align="center" valign="middle" width="32" height="32" bgcolor="{_C_SURFACE}" style="width: 32px; height: 32px; border-radius: 10px; background-color: {_C_SURFACE}; border: 1px solid {_C_LINE}; font-family: {_SANS}; font-size: 11px; font-weight: 800; line-height: 32px; letter-spacing: 0.4px; color: {_C_ACCENT};">{icon}</td>
                            </tr></table>
                          </td>
                          <td valign="middle" style="padding: 14px 0 14px 12px;{border}">
                            <p style="margin: 0; font-family: {_SANS}; font-size: 11px; font-weight: 800; line-height: 1.4; letter-spacing: 1.2px; text-transform: uppercase; color: {_C_TEXT_MUTED};">{label}</p>
                            <p style="margin: 2px 0 0; font-family: {_SERIF}; font-size: 19px; font-weight: 600; line-height: 1.3; color: {_C_TEXT_STRONG};">{value_html}</p>
                          </td>
                        </tr>"""


def _ticket_payment(whatsapp_number: str = "") -> str:
    """Payment instructions: Pix key + where to send the proof, in a soft inset card."""
    phone_html = PAYMENT_PHONE_LABEL
    wa_digits = "".join(ch for ch in whatsapp_number if ch.isdigit())
    if wa_digits:
        wa_url = f"https://wa.me/{wa_digits}?text={quote(PAYMENT_PROOF_MESSAGE)}"
        phone_html = (
            f'<a href="{html.escape(wa_url)}" target="_blank" style="color: {_C_TEXT_STRONG}; '
            f'text-decoration: none;">{PAYMENT_PHONE_LABEL}</a>'
        )
    return f"""
                <!-- Pagamento -->
                <tr>
                  <td class="tk-px" style="padding: 0 32px 24px;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_C_SURFACE_SOFT}" style="background-color: {_C_SURFACE_SOFT}; border: 1px solid {_C_LINE}; border-radius: 18px;">
                      <tr>
                        <td style="padding: 18px 20px 4px;">
                          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                            <tr>
                              <td valign="middle">
                                <p style="margin: 0; font-family: {_SERIF}; font-size: 18px; font-weight: 600; line-height: 1.3; color: {_C_TEXT_STRONG};">Pagamento</p>
                              </td>
                              <td align="right" valign="middle" style="text-align: right; white-space: nowrap;">
                                <span style="display: inline-block; padding: 5px 10px; border-radius: 999px; background-color: {_C_BLUSH}; font-family: {_SANS}; font-size: 11px; font-weight: 800; line-height: 1.2; letter-spacing: 0.4px; color: {_C_PLUM};">Na véspera da consulta</span>
                              </td>
                            </tr>
                          </table>
                          <p style="margin: 8px 0 0; font-family: {_SANS}; font-size: 14px; line-height: 1.55; color: {_C_TEXT_SOFT};">Faça o Pix e envie o comprovante para a Equipe Mulher Viva.</p>
                        </td>
                      </tr>
                      <tr>
                        <td style="padding: 4px 20px 6px;">
                          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                        {_payment_row("PIX", "Chave Pix &middot; CNPJ", f'<span style="letter-spacing: 0.6px;">{PAYMENT_PIX_KEY}</span>')}
                        {_payment_row("&#9742;", "Comprovante via WhatsApp", phone_html, last=True)}
                          </table>
                        </td>
                      </tr>
                    </table>
                  </td>
                </tr>"""


WHATSAPP_MESSAGE = "Olá! Tenho uma consulta agendada e gostaria de falar com a equipe."


def _footer_link(label: str, url: str) -> str:
    return (
        f'<a href="{html.escape(url)}" target="_blank" style="display: inline-block; margin: 0 18px 6px 0; '
        f"font-family: {_SANS}; font-size: 12px; font-weight: 700; color: {_C_TEXT_STRONG}; "
        f'text-decoration: none; white-space: nowrap;">{label}</a>'
    )


def _email_footer(note: str, site_url: str = "", whatsapp_number: str = "") -> str:
    links = ""
    if site_url:
        site_label = urlsplit(site_url).netloc or site_url
        links += _footer_link(html.escape(site_label), site_url)
    wa_digits = "".join(ch for ch in whatsapp_number if ch.isdigit())
    if wa_digits:
        links += _footer_link(
            "WhatsApp", f"https://wa.me/{wa_digits}?text={quote(WHATSAPP_MESSAGE)}"
        )
    links_html = ""
    if links:
        links_html = f"""
                    <p style="margin: 14px 0 0; line-height: 1;">{links}</p>"""

    return f"""          <!-- Rodape -->
          <tr>
            <td style="padding-top: 28px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_C_SURFACE_SOFT}" style="background-color: {_C_SURFACE_SOFT}; border-radius: 20px;">
                <tr>
                  <td class="px-foot" style="padding: 28px 32px 26px;">
                    <table role="presentation" cellpadding="0" cellspacing="0" border="0">
                      <tr>
                        <td valign="middle" style="padding-right: 10px;">
                          <img src="cid:{LOGO_CID}" width="28" height="28" alt="" style="display: block; width: 28px; height: 28px; border: 0; border-radius: 50%;" />
                        </td>
                        <td valign="middle">
                          <span style="font-family: {_SERIF}; font-size: 18px; font-weight: 700; line-height: 1; color: {_C_PLUM};">Mulher Viva</span>
                        </td>
                      </tr>
                    </table>
                    <p style="margin: 14px 0 0; font-family: {_SANS}; font-size: 12px; line-height: 1.65; color: {_C_TEXT_MUTED};">
                      {note}
                    </p>{links_html}
                  </td>
                </tr>
              </table>
            </td>
          </tr>"""


# ---- page frame ----

def _logo_badge() -> str:
    return (
        f'<img src="cid:{LOGO_CID}" width="56" height="56" alt="" style="display: block; '
        f'width: 56px; height: 56px; margin: 0 auto; border: 0; border-radius: 50%;" />'
    )


def _check_badge() -> str:
    return f"""<table role="presentation" align="center" cellpadding="0" cellspacing="0" border="0" style="margin: 0 auto;">
                <tr>
                  <td align="center" valign="middle" width="56" height="56" bgcolor="{_C_ACCENT}" style="width: 56px; height: 56px; border-radius: 50%; background-color: {_C_ACCENT}; background-image: linear-gradient(150deg, {_C_ACCENT} 0%, {_C_PLUM} 100%); box-shadow: 0 12px 28px rgba(94, 47, 82, 0.28); font-family: {_SANS}; font-size: 24px; font-weight: 800; line-height: 56px; color: #ffffff;">&#10003;</td>
                </tr>
              </table>"""


def _title_with_name(title: str, client_name: str) -> str:
    """`title` followed by the patient's first name, when there is one."""
    names = client_name.split()
    if not names:
        return f"{title}."
    return (
        f'{title}, <em style="font-style: italic; color: {_C_ACCENT};">'
        f"{html.escape(names[0])}</em>."
    )


def _email_page(
    *,
    title: str,
    preheader: str,
    badge: str,
    heading: str,
    intro: str,
    cards: str,
    footer_note: str,
    signoff: str = "Com carinho,",
) -> str:
    """The frame of every HTML e-mail: badge and heading, card(s), signature,
    footer. Arguments are HTML: escape user data before passing it."""
    settings = get_settings()
    intro_html = ""
    if intro:
        intro_html = f"""
              <p style="margin: 10px 0 0; font-family: {_SANS}; font-size: 15px; line-height: 1.6; color: {_C_TEXT_SOFT};">{intro}</p>"""
    signature = ""
    if signoff:
        signature = f"""
          <!-- Assinatura -->
          <tr>
            <td align="center" style="padding: 30px 16px 0; text-align: center;">
              <p style="margin: 0; font-family: {_SERIF}; font-size: 16px; font-style: italic; line-height: 1.5; color: {_C_ACCENT};">{signoff}</p>
              <p style="margin: 2px 0 0; font-family: {_SERIF}; font-size: 16px; font-weight: 600; line-height: 1.5; color: {_C_PLUM};">Equipe Mulher Viva</p>
            </td>
          </tr>
"""
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="light only" />
  <meta name="supported-color-schemes" content="light" />
  <title>{title}</title>
  <link href="https://fonts.googleapis.com/css2?family=Lora:ital,wght@0,500;0,600;0,700;1,500&amp;family=Mulish:wght@400;600;700;800&amp;display=swap" rel="stylesheet" />
  <style>
    @media only screen and (max-width: 520px) {{
      .intro-title {{ font-size: 25px !important; }}
      .tk-top {{ padding: 22px 18px 20px !important; }}
      .tk-px {{ padding-left: 20px !important; padding-right: 20px !important; }}
      .tk-info {{ padding-left: 16px !important; }}
      .tk-time {{ font-size: 28px !important; }}
      .tk-price {{ display: none !important; }}
      .tk-price-inline {{ display: block !important; max-height: none !important; overflow: visible !important; }}
      .tk-btn {{ display: block !important; width: 100% !important; padding: 0 0 10px !important; }}
      .px-foot {{ padding-left: 22px !important; padding-right: 22px !important; }}
    }}
  </style>
</head>
<body style="margin: 0; padding: 0; background-color: {_C_BG}; -webkit-text-size-adjust: 100%;">
  <div style="display: none; max-height: 0; overflow: hidden; opacity: 0; mso-hide: all;">{preheader}&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_C_BG}" style="background-color: {_C_BG};">
    <tr>
      <td align="center" style="padding: 36px 12px 44px;">
        <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; width: 100%;">

          <!-- Abertura -->
          <tr>
            <td align="center" style="padding: 0 16px 28px; text-align: center;">
              {badge}
              <h1 class="intro-title" style="margin: 20px 0 0; font-family: {_SERIF}; font-size: 30px; font-weight: 500; line-height: 1.2; color: {_C_TEXT_STRONG};">{heading}</h1>{intro_html}
            </td>
          </tr>
{cards}
{signature}
{_email_footer(footer_note, settings.site_url, settings.clinic_whatsapp)}

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _card(rows: str) -> str:
    return f"""
          <tr>
            <td bgcolor="{_C_SURFACE}" style="background-color: {_C_SURFACE}; border: 1px solid {_C_LINE}; border-radius: 24px; box-shadow: 0 24px 60px rgba(94, 47, 82, 0.10);">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{rows}
              </table>
            </td>
          </tr>"""


_CARD_GAP = """
          <tr><td height="20" style="height: 20px; font-size: 0; line-height: 0;">&nbsp;</td></tr>"""


# ---- appointment ticket ----
#
# `appt` is the dict made by `appointments.snapshot`, plus the `manage_link`,
# `calendar_link` and `ics` that `notifications` derives from it.

def _ticket(appt: dict, sections: str, price: str = "") -> str:
    """Card headed by when and how the appointment happens."""
    day = appt["date"]
    weekday = WEEKDAYS_PT[day.weekday()]
    month = MONTHS_PT[day.month - 1]

    # Desktop: coluna à direita. Mobile: a coluna some e o valor desce para
    # baixo da modalidade (sem espaço para três colunas).
    price_cell = ""
    price_inline = ""
    if price.strip():
        price_inline = f"""
                          <p class="tk-price-inline" style="display: none; max-height: 0; overflow: hidden; mso-hide: all; margin: 10px 0 0; font-family: {_SANS}; font-size: 13px; line-height: 1.4; color: {_C_TEXT_MUTED};">Valor <span style="font-family: {_SERIF}; font-size: 18px; font-weight: 600; color: {_C_TEXT_STRONG};">{html.escape(price.strip())}</span></p>"""
        price_cell = f"""
                        <td class="tk-price" align="right" valign="middle" style="padding-left: 16px; text-align: right; white-space: nowrap;">
                          <p style="margin: 0; font-family: {_SANS}; font-size: 13px; line-height: 1.4; color: {_C_TEXT_MUTED};">Valor</p>
                          <p style="margin: 4px 0 0; font-family: {_SERIF}; font-size: 24px; font-weight: 600; line-height: 1.15; color: {_C_TEXT_STRONG};">{html.escape(price.strip())}</p>
                        </td>"""

    return _card(f"""
                <!-- Ticket: data, horario e modalidade -->
                <tr>
                  <td class="tk-top" bgcolor="{_C_SURFACE_SOFT}" style="padding: 28px 32px 22px; background-color: {_C_SURFACE_SOFT}; background-image: linear-gradient(160deg, {_C_SURFACE_SOFT} 0%, {_C_BG} 55%, {_C_SURFACE_SOFT} 100%); border-radius: 23px 23px 0 0;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                      <tr>
                        <td width="84" valign="middle" style="width: 84px;">
                          <table role="presentation" width="84" cellpadding="0" cellspacing="0" border="0" bgcolor="{_C_PLUM}" style="width: 84px; background-color: {_C_PLUM}; background-image: linear-gradient(160deg, {_C_ACCENT} 0%, {_C_PLUM} 100%); border-radius: 16px; box-shadow: 0 10px 24px rgba(94, 47, 82, 0.25);">
                            <tr>
                              <td align="center" style="padding: 12px 6px 0;">
                                <span style="font-family: {_SANS}; font-size: 11px; font-weight: 800; letter-spacing: 1.6px; color: {_C_BLUSH};">{month[:3].upper()}</span>
                              </td>
                            </tr>
                            <tr>
                              <td align="center" style="padding: 0 6px;">
                                <span style="font-family: {_SERIF}; font-size: 36px; font-weight: 500; line-height: 1.15; color: #ffffff;">{day.day}</span>
                              </td>
                            </tr>
                            <tr>
                              <td align="center" style="padding: 0 6px 12px;">
                                <span style="font-family: {_SANS}; font-size: 11px; font-weight: 800; letter-spacing: 1.6px; color: {_C_BLUSH};">{weekday[:3].upper()}</span>
                              </td>
                            </tr>
                          </table>
                        </td>
                        <td class="tk-info" valign="middle" style="padding-left: 22px;">
                          <p style="margin: 0; font-family: {_SANS}; font-size: 14px; line-height: 1.4; color: {_C_TEXT_SOFT};">{weekday.capitalize()}, {day.day} de {month}</p>
                          <p style="margin: 4px 0 0; font-family: {_SERIF}; line-height: 1.15; color: {_C_TEXT_STRONG};"><span class="tk-time" style="font-size: 34px; font-weight: 600;">{format_time_pt(appt["start_time"])}</span><span style="font-size: 18px; font-weight: 500; color: {_C_TEXT_SOFT};"> às {format_time_pt(appt["end_time"])}</span></p>
                          <p style="margin: 8px 0 0; font-family: {_SANS}; font-size: 14px; font-weight: 700; line-height: 1.4; color: {_C_ACCENT};"><span style="display: inline-block; width: 8px; height: 8px; border-radius: 50%; background-color: {_C_PINK}; vertical-align: middle; margin-right: 8px;"></span>{html.escape(modality_label(appt["type"]))}</p>{price_inline}
                        </td>{price_cell}
                      </tr>
                    </table>
                  </td>
                </tr>
{_ticket_perforation()}
{sections}""")


def _ticket_specialty(appt: dict, label: str = "Você vai ser atendida em") -> str:
    return f"""
                <!-- Especialidade -->
                <tr>
                  <td class="tk-px" style="padding: 14px 32px 20px;">
                    {_ticket_label(label)}
                    <p style="margin: 4px 0 0; font-family: {_SERIF}; font-size: 22px; font-weight: 500; line-height: 1.3; color: {_C_TEXT_STRONG};">{html.escape(appt["specialty_name"])}</p>
                  </td>
                </tr>
"""


def _ticket_buttons(*buttons: tuple[str, str]) -> str:
    """Row of (label, url) buttons, the first one filled. Those without a url
    are left out; two share the row on desktop and stack on mobile."""
    shown = [(label, url) for label, url in buttons if url]
    if not shown:
        return ""
    rendered = [
        _ticket_button(label, url, primary=index == 0) for index, (label, url) in enumerate(shown)
    ]
    if len(rendered) == 2:
        cells = f"""<td class="tk-btn" width="50%" valign="top" style="width: 50%; padding-right: 6px;">
                          {rendered[0]}
                        </td>
                        <td class="tk-btn" width="50%" valign="top" style="width: 50%; padding-left: 6px;">
                          {rendered[1]}
                        </td>"""
    else:
        cells = f"""<td valign="top">
                          {rendered[0]}
                        </td>"""
    return f"""{_ticket_divider()}
                <tr>
                  <td class="tk-px" style="padding: 22px 32px 24px;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                      <tr>
                        {cells}
                      </tr>
                    </table>
                  </td>
                </tr>"""


def _ticket_location(appt: dict, with_map: bool) -> str:
    """Clinic address, for in-person appointments with one configured."""
    settings = get_settings()
    if appt["type"] == "online" or not settings.clinic_address.strip():
        return ""
    map_image_url = ""
    if with_map:
        map_image_url = settings.clinic_map_image_url or f"cid:{MAP_CID}"
    return _ticket_map(settings.clinic_address, map_image_url)


def _detail_row(label: str, value: str) -> str:
    return f"""
                <tr>
                  <td class="tk-px" style="padding: 0 32px 16px;">
                    {_ticket_label(label)}
                    <p style="margin: 2px 0 0; font-family: {_SANS}; font-size: 15px; font-weight: 600; line-height: 1.5; color: {_C_TEXT_STRONG}; word-break: break-word;">{html.escape(value)}</p>
                  </td>
                </tr>"""


def _when(appt: dict) -> str:
    return f"{format_date_pt(appt['date'])} às {format_time_pt(appt['start_time'])}"


def _appointment_preheader(appt: dict) -> str:
    return (
        f"{format_date_pt(appt['date']).capitalize()}, às {format_time_pt(appt['start_time'])}"
        f" &middot; {html.escape(appt['specialty_name'])}"
    )


_NOTE_BOOKING = (
    "Mensagem automática sobre o seu agendamento. Por favor, não responda este e-mail."
)


# ---- the e-mails ----

def _full_booking_html(appt: dict, title: str, intro: str) -> str:
    """Everything the patient needs for the appointment, under `title`."""
    settings = get_settings()
    ticket = _ticket(
        appt,
        _ticket_specialty(appt)
        + _ticket_payment(settings.clinic_whatsapp)
        + _ticket_buttons(
            ("Adicionar à agenda", appt.get("calendar_link", "")),
            ("Gerenciar consulta", appt.get("manage_link", "")),
        )
        + _ticket_location(appt, with_map=True),
        price=settings.consultation_price,
    )
    return _email_page(
        title=title,
        preheader=_appointment_preheader(appt),
        badge=_check_badge(),
        heading=_title_with_name(title, appt["client_name"]),
        intro=intro,
        cards=ticket,
        footer_note=_NOTE_BOOKING,
    )


def booking_confirmation_html(appt: dict) -> str:
    return _full_booking_html(appt, "Consulta confirmada", "Será um prazer receber você.")


def booking_rescheduled_html(appt: dict) -> str:
    return _full_booking_html(
        appt, "Consulta remarcada", "Sua consulta tem um novo horário. Confira os detalhes:"
    )


def booking_reminder_html(appt: dict) -> str:
    ticket = _ticket(
        appt,
        _ticket_specialty(appt)
        + _ticket_buttons(("Gerenciar consulta", appt.get("manage_link", "")))
        + _ticket_location(appt, with_map=False),
    )
    return _email_page(
        title="Lembrete de consulta",
        preheader=_appointment_preheader(appt),
        badge=_logo_badge(),
        heading=_title_with_name("Sua consulta é amanhã", appt["client_name"]),
        intro="Este é um lembrete. Aqui estão os detalhes:",
        cards=ticket,
        footer_note=_NOTE_BOOKING,
        signoff="Até amanhã,",
    )


def booking_links_html(client_name: str, appts: list[dict]) -> str:
    """Every upcoming appointment with its manage link.

    Sent when the patient asks for their manage link(s) again from the site.
    """
    plural = len(appts) > 1
    title = "Suas consultas" if plural else "Sua consulta"
    intro = (
        "Aqui estão os links pessoais das suas próximas consultas. Por eles você pode reagendar ou cancelar sem precisar ligar."
        if plural
        else "Aqui está o link pessoal da sua próxima consulta. Por ele você pode reagendar ou cancelar sem precisar ligar."
    )
    tickets = _CARD_GAP.join(
        _ticket(
            appt,
            _ticket_specialty(appt)
            + _ticket_buttons(("Reagendar ou cancelar", appt.get("manage_link", ""))),
        )
        for appt in appts
    )
    return _email_page(
        title="Seu link de gerenciamento",
        preheader=intro,
        badge=_logo_badge(),
        heading=_title_with_name(title, client_name),
        intro=intro,
        cards=tickets,
        footer_note=(
            "Você recebeu este e-mail porque pediu seu link de gerenciamento em nosso site. "
            "Se não foi você, pode ignorá-lo. Os links são pessoais: não os compartilhe."
        ),
    )


def internal_new_booking_html(appt: dict) -> str:
    contact = " · ".join(filter(None, (appt.get("client_email"), appt.get("client_phone"))))
    details = [("Paciente", appt["client_name"]), ("Contato", contact)]
    details += [
        ("Motivo", (appt.get("reason") or "").strip()),
        ("Observações", (appt.get("notes") or "").strip()),
    ]
    ticket = _ticket(
        appt,
        _ticket_specialty(appt, label="Especialidade")
        + "".join(_detail_row(label, value) for label, value in details if value)
        + _ticket_buttons(("Abrir agenda", get_settings().public_base_url.rstrip("/"))),
    )
    return _email_page(
        title="Novo agendamento",
        preheader=_appointment_preheader(appt),
        badge=_logo_badge(),
        heading="Novo pedido de agendamento",
        intro="Primeira consulta" if appt.get("is_first_visit") else "Novo agendamento",
        cards=ticket,
        footer_note="Notificação interna da equipe.",
        signoff="",
    )


def marketing_blog_post_html(
    title: str,
    excerpt: str,
    post_url: str,
    image_url: str = "",
    unsubscribe_note: str = "",
) -> str:
    title_esc = html.escape(title)
    cover = ""
    if image_url:
        cover = f"""
                <tr>
                  <td class="tk-px" style="padding: 28px 32px 0;">
                    <img src="{html.escape(image_url)}" alt="" width="534" style="width: 100%; max-width: 534px; border-radius: 16px; display: block;" />
                  </td>
                </tr>"""
    card = _card(f"""{cover}
                <tr>
                  <td class="tk-px" style="padding: 24px 32px;">
                    <p style="margin: 0; font-family: {_SANS}; font-size: 16px; line-height: 1.6; color: {_C_TEXT_SOFT};">{html.escape(excerpt)}</p>
                  </td>
                </tr>
{_ticket_buttons(("Ler publicação completa", post_url))}""")
    return _email_page(
        title=title_esc,
        preheader="Novidade no blog",
        badge=_logo_badge(),
        heading=title_esc,
        intro="Novidade no blog",
        cards=card,
        footer_note=(
            html.escape(unsubscribe_note)
            or "Você recebeu este email por já ter contato com nossa clínica."
        ),
    )


# ---- sending (Resend) ----

def _send_resend(
    to_email: str,
    subject: str,
    body_html: str,
    ics: str | None = None,
    log_label: str = "email",
) -> bool:
    settings = get_settings()
    if not settings.resend_api_key:
        logger.info("RESEND_API_KEY ausente; %s nao enviado", log_label)
        return False

    payload = {
        "from": settings.email_from,
        "to": [to_email],
        "subject": subject,
        "html": body_html,
    }
    attachments = []
    if ics:
        attachments.append(
            {
                "filename": "consulta.ics",
                "content": base64.b64encode(ics.encode("utf-8")).decode("ascii"),
            }
        )
    for cid, filename in _INLINE_ASSETS.items():
        # Só as imagens que o template usou (dado do usuário tem as aspas escapadas).
        if f'src="cid:{cid}"' not in body_html:
            continue
        attachments.append(
            {
                "filename": filename,
                "content": base64.b64encode((EMAIL_ASSETS_DIR / filename).read_bytes()).decode("ascii"),
                "content_id": cid,
            }
        )
    if attachments:
        payload["attachments"] = attachments

    try:
        resp = httpx.post(
            RESEND_API_URL,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        return True
    except Exception:
        logger.warning("Falha ao enviar %s para %s", log_label, to_email, exc_info=True)
        return False


def send_booking_confirmation(appt: dict) -> bool:
    return _send_resend(
        appt["client_email"],
        f"Consulta confirmada — {_when(appt)}",
        booking_confirmation_html(appt),
        ics=appt.get("ics"),
        log_label="email de confirmacao",
    )


def send_booking_rescheduled(appt: dict) -> bool:
    return _send_resend(
        appt["client_email"],
        f"Consulta remarcada — {_when(appt)}",
        booking_rescheduled_html(appt),
        ics=appt.get("ics"),
        log_label="email de remarcacao",
    )


def send_booking_reminder(appt: dict) -> bool:
    return _send_resend(
        appt["client_email"],
        f"Lembrete: sua consulta é amanhã, {format_date_pt(appt['date'])}",
        booking_reminder_html(appt),
        log_label="lembrete de consulta",
    )


def send_booking_links(to_email: str, client_name: str, appts: list[dict]) -> bool:
    subject = (
        "Seus links para reagendar ou cancelar"
        if len(appts) > 1
        else "Seu link para reagendar ou cancelar"
    )
    return _send_resend(
        to_email,
        subject,
        booking_links_html(client_name, appts),
        log_label="email de links de gerenciamento",
    )


def send_internal_new_booking(to_email: str, appt: dict) -> bool:
    return _send_resend(
        to_email,
        f"Novo agendamento — {appt['client_name']} em {format_date_pt(appt['date'])}",
        internal_new_booking_html(appt),
        log_label="notificacao interna de agendamento",
    )


def send_marketing_blog_post(
    to_email: str,
    title: str,
    excerpt: str,
    post_url: str,
    image_url: str = "",
    subject: str | None = None,
) -> bool:
    body_html = marketing_blog_post_html(
        title=title, excerpt=excerpt, post_url=post_url, image_url=image_url
    )
    return _send_resend(
        to_email,
        subject or title,
        body_html,
        log_label="email de marketing (blog)",
    )
