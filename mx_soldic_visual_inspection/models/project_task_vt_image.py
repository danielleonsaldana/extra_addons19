# -*- coding: utf-8 -*-
import base64
import io
import logging
import math

from markupsafe import Markup
from PIL import Image, ImageDraw, ImageFont

from odoo import api, fields, models
from odoo.tools import file_path

_logger = logging.getLogger(__name__)


def _marker_geometry(m, W, H):
    """Misma geometría que el marcador en pantalla (joint_marker.js)."""
    s = max(W, H) / 48.0
    tip = (m["x"] * W, m["y"] * H)
    lab = (m["lx"] * W, m["ly"] * H)
    r = s * 1.25
    dx, dy = tip[0] - lab[0], tip[1] - lab[1]
    length = math.hypot(dx, dy) or 1.0
    dx, dy = dx / length, dy / length
    head = s * 0.9
    start = (lab[0] + dx * r, lab[1] + dy * r)
    base = (tip[0] - dx * head, tip[1] - dy * head)
    nx, ny = -dy, dx
    arrow = [tip, (base[0] + nx * head * 0.45, base[1] + ny * head * 0.45),
             (base[0] - nx * head * 0.45, base[1] - ny * head * 0.45)]
    return {"s": s, "lab": lab, "line": (start, base), "show_line": length > r + head * 0.5,
            "arrow": arrow, "font": s * 1.05, "stroke": s * 0.2}


class ProjectTaskVtImage(models.Model):
    _name = "project.task.vt.image"
    _description = "Plano / imagen de Inspección Visual"
    _order = "task_id, sequence, id"

    task_id = fields.Many2one("project.task", string="Tarea", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(string="Vista", required=True, default="Vista")
    image = fields.Image(string="Plano", required=True, max_width=1920, max_height=1920)
    annotated_image = fields.Image(
        string="Plano con juntas", max_width=1920, max_height=1920, copy=False, readonly=True,
        help="Se genera al guardar las juntas marcadas. Es la imagen que sale en el croquis del PDF.",
    )
    markers = fields.Json(string="Marcadores", copy=False, default=list)
    include_in_report = fields.Boolean(
        string="Incluir en el reporte", default=True,
        help="Si está activo, este plano (con sus juntas marcadas) sale en el croquis del PDF.",
    )
    marker_count = fields.Integer(string="Juntas", compute="_compute_marker_count")
    line_ids = fields.One2many("project.task.vt.line", "image_id", string="Juntas de esta vista")

    @api.depends("markers")
    def _compute_marker_count(self):
        for rec in self:
            rec.marker_count = len(rec.markers or [])

    def _vt_marker_offset(self):
        """Número de juntas marcadas en los planos anteriores (la numeración es continua)."""
        self.ensure_one()
        offset = 0
        for img in self.task_id.vt_image_ids:
            if img == self:
                break
            offset += len(img.markers or [])
        return offset

    def _vt_render_annotated(self):
        """Dibuja las marcas sobre el plano en el servidor (respaldo si no hay imagen anotada)."""
        self.ensure_one()
        im = Image.open(io.BytesIO(base64.b64decode(self.image))).convert("RGB")
        W, H = im.size
        draw = ImageDraw.Draw(im)
        blue = (31, 95, 214)
        offset = self._vt_marker_offset()
        for i, m in enumerate(self.markers or []):
            g = _marker_geometry(m, W, H)
            width = max(1, int(round(g["stroke"])))
            if g["show_line"]:
                draw.line(g["line"], fill=blue, width=width)
            draw.polygon(g["arrow"], fill=blue)
            try:
                font = ImageFont.truetype(file_path("web/static/fonts/google/Open_Sans/Open_Sans-Bold.ttf"),
                                          max(8, int(g["font"])))
            except Exception:
                font = ImageFont.load_default()
            draw.text(g["lab"], "J%d" % (offset + i + 1), fill=(0, 0, 0), font=font, anchor="mm",
                      stroke_width=max(1, int(g["stroke"] * 1.1)), stroke_fill=(255, 255, 255))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
        return base64.b64encode(buf.getvalue())

    def _vt_report_image(self):
        """Imagen para el PDF: siempre con las juntas marcadas cuando las hay."""
        self.ensure_one()
        if self.annotated_image:
            return self.annotated_image
        if self.markers:
            try:
                return self._vt_render_annotated()
            except Exception:
                _logger.exception("No se pudo dibujar las marcas del plano %s", self.id)
        return self.image

    # ---------------- Trazabilidad en el chatter de la tarea ----------------
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            rec.task_id.message_post(body=Markup("Plano agregado: <b>%s</b>") % rec.name)
        return records

    def write(self, vals):
        if "image" in vals:
            # Si cambia la imagen base, las marcas anteriores ya no corresponden
            vals.setdefault("annotated_image", False)
        res = super().write(vals)
        if not self.env.context.get("vt_no_log"):
            for rec in self:
                changes = []
                if "image" in vals:
                    changes.append("se reemplazó la imagen")
                if "name" in vals:
                    changes.append("nombre: %s" % rec.name)
                if "include_in_report" in vals:
                    changes.append("se incluye en el reporte" if rec.include_in_report else "ya no sale en el reporte")
                if changes:
                    rec.task_id.message_post(body=Markup("Plano <b>%s</b>: %s") % (rec.name, ", ".join(changes)))
        return res

    def unlink(self):
        for rec in self:
            rec.task_id.message_post(
                body=Markup("Plano eliminado: <b>%s</b> (%s juntas marcadas)") % (rec.name, rec.marker_count))
        return super().unlink()
