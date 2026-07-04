"""generar_icono.py — Genera la marca de Ascam ("nodo") con Pillow.

Marca monocromática: tres puntos negros conectados en triángulo sobre
fondo blanco con esquinas redondeadas. Coordenadas de referencia sobre
lienzo de 130 (espec del usuario): esquinas r16, círculos en (65,40),
(38,88) y (92,88), líneas de 2px entre los tres.

Produce:
  - icono.ico  (raíz)  16/32/48/256 — ventana, alt-tab, barra de tareas
  - icono.png  (raíz)  256px — reemplaza el PNG legado que lista el README

Cada tamaño se dibuja por separado (no un solo master reescalado): a 16px
una línea de 2px·escala mediría 0.25px y desaparecería, así que línea y
radio de punto tienen mínimos absolutos en píxeles finales.

El SVG del sidebar (ui/assets/icons/marca.svg + símbolo #i-marca inline
en index.html) se mantiene a mano: es la misma geometría en viewBox 24.

Uso: python generar_icono.py
"""

from PIL import Image, ImageDraw

NEGRO  = (10, 10, 10, 255)      # #0A0A0A
BLANCO = (255, 255, 255, 255)   # #FFFFFF

# Geometría de referencia (lienzo 130)
REF        = 130
RADIO_ESQ  = 16
PUNTOS_REF = [(65, 40), (38, 88), (92, 88)]  # arriba, abajo-izq, abajo-der
RADIO_PTO  = 9
ANCHO_LIN  = 2

SS = 8  # factor de supermuestreo (se dibuja grande y se baja con LANCZOS)


def dibujar_marca(tamano):
    esc = tamano / REF
    lado = tamano * SS
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    d.rounded_rectangle(
        [0, 0, lado - 1, lado - 1],
        radius=RADIO_ESQ * esc * SS,
        fill=BLANCO,
    )

    # Mínimos en píxeles FINALES para que la marca sobreviva a 16x16
    ancho = max(ANCHO_LIN * esc, 1.0) * SS
    radio = max(RADIO_PTO * esc, 1.6) * SS
    puntos = [(x * esc * SS, y * esc * SS) for x, y in PUNTOS_REF]

    for a, b in ((0, 1), (0, 2), (1, 2)):
        d.line([puntos[a], puntos[b]], fill=NEGRO, width=round(ancho))
    for x, y in puntos:
        d.ellipse([x - radio, y - radio, x + radio, y + radio], fill=NEGRO)

    return img.resize((tamano, tamano), Image.LANCZOS)


if __name__ == "__main__":
    tamanos = [16, 32, 48, 256]
    imagenes = [dibujar_marca(t) for t in tamanos]

    imagenes[-1].save(
        "icono.ico",
        format="ICO",
        append_images=imagenes[:-1],
        sizes=[(t, t) for t in tamanos],
    )
    imagenes[-1].save("icono.png", format="PNG")

    print("Generados: icono.ico (16/32/48/256) e icono.png (256)")
