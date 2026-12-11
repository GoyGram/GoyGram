use fontdue::{Font, FontSettings};
use std::{
    fs::{self, File},
    io::BufWriter,
    path::Path,
};

pub const PALETTE: [u8; 9] = [25, 58, 86, 112, 138, 161, 183, 202, 218];
const INK: u8 = 25;
const GRID: u8 = 218;

pub struct Fonts {
    regular: Font,
    bold: Font,
}

impl Fonts {
    pub fn load() -> Result<Self, Box<dyn std::error::Error>> {
        let dir = std::env::var("BENCH_FONT_DIR")
            .unwrap_or_else(|_| "/usr/share/fonts/truetype/dejavu".to_owned());
        Ok(Self {
            regular: Font::from_bytes(
                fs::read(Path::new(&dir).join("DejaVuSans.ttf"))?,
                FontSettings::default(),
            )?,
            bold: Font::from_bytes(
                fs::read(Path::new(&dir).join("DejaVuSans-Bold.ttf"))?,
                FontSettings::default(),
            )?,
        })
    }
}

pub struct Canvas<'f> {
    fonts: &'f Fonts,
    width: i32,
    height: i32,
    pixels: Vec<u8>,
}

impl<'f> Canvas<'f> {
    pub fn new(fonts: &'f Fonts, width: i32, height: i32) -> Self {
        Self {
            fonts,
            width,
            height,
            pixels: vec![255; (width * height) as usize],
        }
    }

    fn set(&mut self, x: i32, y: i32, shade: u8, opacity: u8) {
        if x >= 0 && y >= 0 && x < self.width && y < self.height {
            let p = &mut self.pixels[(y * self.width + x) as usize];
            *p = ((u16::from(shade) * u16::from(opacity)
                + u16::from(*p) * u16::from(255 - opacity))
                / 255) as u8;
        }
    }

    pub fn rect(&mut self, x: i32, y: i32, w: i32, h: i32, shade: u8) {
        for dy in y.max(0)..(y + h).min(self.height) {
            let start = (dy * self.width + x.max(0).min(self.width)) as usize;
            let end = (dy * self.width + (x + w).max(0).min(self.width)) as usize;
            if start < end {
                self.pixels[start..end].fill(shade);
            }
        }
    }

    pub fn line(&mut self, a: (i32, i32), b: (i32, i32), shade: u8, width: i32, pattern: usize) {
        let ((x0, y0), (x1, y1)) = (a, b);
        let n = (x1 - x0).abs().max((y1 - y0).abs()).max(1);
        for i in 0..=n {
            let k = i as usize;
            if pattern != 0 && k % (pattern * 3) >= pattern * 2 {
                continue;
            }
            let x = x0 + (x1 - x0) * i / n;
            let y = y0 + (y1 - y0) * i / n;
            self.rect(x - width / 2, y - width / 2, width, width, shade);
        }
    }

    fn glyph(
        &mut self,
        ch: char,
        x: i32,
        baseline: i32,
        size: f32,
        bold: bool,
        shade: u8,
        angle: f32,
    ) -> f32 {
        let font = if bold {
            &self.fonts.bold
        } else {
            &self.fonts.regular
        };
        let (m, alpha) = font.rasterize(ch, size);
        let (sin, cos) = angle.sin_cos();
        for iy in 0..m.height {
            for ix in 0..m.width {
                let px = (m.xmin + ix as i32) as f32;
                let py = (-(m.ymin + m.height as i32) + iy as i32) as f32;
                self.set(
                    x + (px * cos - py * sin).round() as i32,
                    baseline + (px * sin + py * cos).round() as i32,
                    shade,
                    alpha[iy * m.width + ix],
                );
            }
        }
        m.advance_width
    }

    pub fn text(&mut self, s: &str, x: i32, baseline: i32, size: f32, bold: bool, shade: u8) {
        self.rotated(s, x, baseline, size, bold, shade, 0.);
    }

    fn rotated(
        &mut self,
        s: &str,
        x: i32,
        baseline: i32,
        size: f32,
        bold: bool,
        shade: u8,
        angle: f32,
    ) {
        let (sin, cos) = angle.sin_cos();
        let mut at: f32 = 0.;
        for ch in s.chars() {
            at += self.glyph(
                ch,
                x + (at * cos).round() as i32,
                baseline + (at * sin).round() as i32,
                size,
                bold,
                shade,
                angle,
            );
        }
    }

    pub fn measure(&self, s: &str, size: f32, bold: bool) -> i32 {
        let f = if bold {
            &self.fonts.bold
        } else {
            &self.fonts.regular
        };
        s.chars()
            .map(|c| f.metrics(c, size).advance_width)
            .sum::<f32>()
            .ceil() as i32
    }

    fn centered(&mut self, s: &str, x: i32, baseline: i32, size: f32, bold: bool, shade: u8) {
        self.text(
            s,
            x - self.measure(s, size, bold) / 2,
            baseline,
            size,
            bold,
            shade,
        );
    }

    pub fn heading(&mut self, title: &str, subtitle: &str) {
        self.text(title, 64, 66, 43., true, INK);
        self.text(subtitle, 65, 110, 21., false, 76);
        self.line((64, 137), (self.width - 64, 137), 231, 1, 0);
        assert!(
            self.measure(title, 43., true) <= self.width - 128,
            "Title too wide: {title}"
        );
        assert!(
            self.measure(subtitle, 21., false) <= self.width - 128,
            "Subtitle too wide: {subtitle}"
        );
    }

    pub fn save(self, path: &Path) -> Result<(), Box<dyn std::error::Error>> {
        let mut encoder = png::Encoder::new(
            BufWriter::new(File::create(path)?),
            self.width as u32,
            self.height as u32,
        );
        encoder.set_color(png::ColorType::Grayscale);
        encoder.set_depth(png::BitDepth::Eight);
        encoder.write_header()?.write_image_data(&self.pixels)?;
        Ok(())
    }

    fn symbol(&mut self, x: i32, y: i32, shade: u8, variant: usize) {
        for dy in -6_i32..=6 {
            for dx in -6_i32..=6 {
                if match variant % 4 {
                    0 => dx * dx + dy * dy <= 36,
                    1 => true,
                    2 => dx.abs() + dy.abs() <= 7,
                    _ => dx.abs() <= 2 || dy.abs() <= 2,
                } {
                    self.set(x + dx, y + dy, shade, 255);
                }
            }
        }
    }
}

pub fn number(n: f64) -> String {
    if n == 0. {
        "0".into()
    } else if n >= 1_000. {
        format!("{n:.0}")
    } else if n >= 30. {
        format!("{n:.1}")
    } else if n >= 0.1 {
        format!("{n:.2}")
    } else {
        format!("{n:.3}")
    }
}

pub fn bars<'f>(
    f: &'f Fonts,
    title: &str,
    sub: &str,
    rows: &[(String, f64)],
    unit: &str,
) -> Canvas<'f> {
    assert!(!rows.is_empty(), "No bar observations for {title}");
    let height = (245 + rows.len() as i32 * 61).max(450);
    let mut c = Canvas::new(f, 1470, height);
    c.heading(title, sub);
    let x0 = (rows
        .iter()
        .map(|(s, _)| c.measure(s, 21., false))
        .max()
        .unwrap_or(200)
        + 91)
        .max(245);
    let w = 1298 - x0;
    let ymax = height - 75;
    let max = rows
        .iter()
        .map(|r| r.1)
        .reduce(f64::max)
        .unwrap()
        .max(0.001);
    for i in 0..=5 {
        let x = x0 + i * w / 5;
        c.line((x, 167), (x, ymax), GRID, 1, 0);
        c.centered(
            &number(max * f64::from(i) / 5.),
            x,
            ymax + 27,
            16.,
            false,
            69,
        );
    }
    let step = (ymax - 175) / rows.len() as i32;
    for (i, (label, val)) in rows.iter().enumerate() {
        let y = 175 + step * i as i32 + step / 2;
        let barw = (*val / max * f64::from(w)).round() as i32;
        c.text(
            label,
            x0 - 18 - c.measure(label, 21., false),
            y + 7,
            21.,
            false,
            INK,
        );
        c.rect(x0, y - 16, barw.max(2), 32, PALETTE[i % PALETTE.len()]);
        c.text(&number(*val), x0 + barw + 13, y + 6, 18., true, INK);
    }
    c.centered(unit, x0 + w / 2, height - 16, 19., false, INK);
    c
}

pub fn lines<'f>(
    f: &'f Fonts,
    title: &str,
    sub: &str,
    series: &[(String, Vec<f64>)],
    labels: &[String],
    xunit: &str,
    yunit: &str,
    log: bool,
) -> Canvas<'f> {
    let mut c = Canvas::new(
        f,
        1470,
        760 + ((series.len().saturating_sub(6) + 2) / 3) as i32 * 40,
    );
    c.heading(title, sub);
    c.text(yunit, 109, 174, 19., true, INK);
    let l = labels
        .first()
        .map(|s| 64 + c.measure(s, 17., false) / 2)
        .unwrap_or(110)
        .max(110);
    let r = labels
        .last()
        .map(|s| c.width - 64 - c.measure(s, 17., false) / 2)
        .unwrap_or(1403)
        .min(1403);
    let t = 208;
    let b = c.height - 135 - ((series.len() + 2) / 3) as i32 * 34;
    let transform = |n: f64| if log { n.log10() } else { n };
    let valid: Vec<_> = series
        .iter()
        .flat_map(|s| s.1.iter().copied())
        .filter(|n| n.is_finite() && (!log || *n > 0.))
        .collect();
    assert!(!valid.is_empty(), "No line observations for {title}");
    let lo = if log {
        transform(valid.iter().copied().reduce(f64::min).unwrap()).floor()
    } else {
        0.
    };
    let hi = if log {
        transform(valid.iter().copied().reduce(f64::max).unwrap())
            .ceil()
            .max(lo + 1.)
    } else {
        valid.into_iter().reduce(f64::max).unwrap().max(1.) * 1.04
    };
    for i in 0..=5 {
        let y = b - (b - t) * i / 5;
        let val = lo + (hi - lo) * f64::from(i) / 5.;
        let tick = number(if log { 10_f64.powf(val) } else { val });
        c.text(
            &tick,
            l - c.measure(&tick, 16., false) - 12,
            y + 5,
            16.,
            false,
            69,
        );
        c.line((l, y), (r, y), GRID, 1, 0);
    }
    let px = |i: usize| {
        if labels.len() == 1 {
            (l + r) / 2
        } else {
            l + (r - l) * i as i32 / (labels.len() - 1) as i32
        }
    };
    for (i, label) in labels.iter().enumerate() {
        c.centered(label, px(i), b + 31, 17., false, INK);
        c.line((px(i), t), (px(i), b), 236, 1, 0);
    }
    c.centered(xunit, (l + r) / 2, b + 69, 20., true, INK);
    for (i, (name, values)) in series.iter().enumerate() {
        let shade = PALETTE[i % 7];
        let mut prev = None;
        for (j, val) in values.iter().enumerate() {
            if !val.is_finite() || (log && *val <= 0.) {
                prev = None;
                continue;
            }
            let y = (f64::from(b) - ((transform(*val) - lo) / (hi - lo)) * f64::from(b - t)).round()
                as i32;
            let point = (px(j), y);
            if let Some(a) = prev {
                c.line(a, point, shade, 3, if i % 4 == 0 { 0 } else { 4 + i % 4 });
            }
            c.symbol(point.0, point.1, shade, i);
            prev = Some(point);
        }
        let (x, y) = (82 + (i % 3) as i32 * 460, b + 112 + (i / 3) as i32 * 34);
        c.line(
            (x, y - 5),
            (x + 30, y - 5),
            shade,
            3,
            if i % 4 == 0 { 0 } else { 4 + i % 4 },
        );
        c.symbol(x + 16, y - 5, shade, i);
        c.text(name, x + 42, y, 17., false, INK);
    }
    c
}

pub fn ratios<'f>(f: &'f Fonts, title: &str, sub: &str, rows: &[(String, f64)]) -> Canvas<'f> {
    let mut c = Canvas::new(f, 1470, 260 + rows.len() as i32 * 37);
    c.heading(title, sub);
    let l = 382;
    let r = 1338;
    let top = 175;
    let b = c.height - 72;
    let lo = rows.iter().map(|x| x.1.log10()).fold(0., f64::min).floor();
    let hi = rows
        .iter()
        .map(|x| x.1.log10())
        .fold(0., f64::max)
        .ceil()
        .max(lo + 1.);
    let xpos = |value: f64| {
        (f64::from(l) + (value.log10() - lo) / (hi - lo) * f64::from(r - l)).round() as i32
    };
    for tick in lo as i32..=hi as i32 {
        let ratio = 10_f64.powi(tick);
        let x = xpos(ratio);
        c.line(
            (x, top),
            (x, b),
            if tick == 0 { 62 } else { GRID },
            if tick == 0 { 2 } else { 1 },
            if tick == 0 { 5 } else { 0 },
        );
        c.centered(&format!("{}x", number(ratio)), x, b + 27, 16., false, 52);
    }
    for (i, (s, v)) in rows.iter().enumerate() {
        let y = top + 11 + i as i32 * 37;
        c.text(s, l - 13 - c.measure(s, 18., false), y + 5, 18., false, INK);
        c.line((xpos(1.), y), (xpos(*v), y), 120, 2, 0);
        c.symbol(xpos(*v), y, INK, if s.starts_with("parse") { 0 } else { 1 });
    }
    c.centered(
        "Speed ratio vs. 0.8.34 (log scale)",
        (r + l) / 2,
        c.height - 16,
        19.,
        false,
        INK,
    );
    c
}

pub fn donut<'f>(f: &'f Fonts, title: &str, sub: &str, values: [usize; 3]) -> Canvas<'f> {
    let mut c = Canvas::new(f, 1470, 680);
    c.heading(title, sub);
    let total = values.iter().sum::<usize>();
    assert!(total > 0);
    let (x0, y0) = (530, 405);
    for y in -200_i32..=200 {
        for x in -200_i32..=200 {
            let r2 = x * x + y * y;
            if r2 > 200 * 200 || r2 < 116 * 116 {
                continue;
            }
            let theta = (f64::from(y).atan2(f64::from(x)) + std::f64::consts::FRAC_PI_2)
                .rem_euclid(std::f64::consts::TAU);
            let rank = theta / std::f64::consts::TAU * total as f64;
            c.set(
                x + x0,
                y + y0,
                if rank < values[0] as f64 {
                    58
                } else if rank < (values[0] + values[1]) as f64 {
                    137
                } else {
                    205
                },
                255,
            );
        }
    }
    c.centered(&total.to_string(), x0, y0 - 4, 53., true, INK);
    c.centered("matched cases", x0, y0 + 38, 23., false, INK);
    for (i, label) in ["Faster", "Within 5%", "Slower"].iter().enumerate() {
        let y = 342 + i as i32 * 65;
        c.rect(874, y - 24, 39, 31, [58, 137, 205][i]);
        c.text(&format!("{label}: {}", values[i]), 934, y, 25., false, INK);
    }
    c
}

pub fn heat<'f>(
    f: &'f Fonts,
    title: &str,
    sub: &str,
    ys: &[String],
    xs: &[String],
    z: &[Vec<f64>],
) -> Canvas<'f> {
    let mut c = Canvas::new(f, 1540, 515 + ys.len() as i32 * 38);
    c.heading(title, sub);
    let l = 261;
    let w = 1186;
    let t = 177;
    for (i, row) in z.iter().enumerate() {
        let y = t + i as i32 * 38;
        c.text(
            &ys[i],
            l - 14 - c.measure(&ys[i], 18., false),
            y + 25,
            18.,
            false,
            INK,
        );
        for (j, &n) in row.iter().enumerate() {
            let a = l + w * j as i32 / xs.len() as i32;
            let b = l + w * (j + 1) as i32 / xs.len() as i32;
            let colour = if n.is_finite() {
                (138. - 58. * n.clamp(-2., 2.)) as u8
            } else {
                237
            };
            c.rect(a, y, b - a - 1, 36, colour);
            if !n.is_finite() {
                c.line((a + 3, y + 30), (b - 4, y + 5), 188, 1, 0);
            }
        }
    }
    let b = t + ys.len() as i32 * 38;
    for (j, s) in xs.iter().enumerate() {
        let x = l + w * (2 * j + 1) as i32 / (2 * xs.len() as i32);
        c.rotated(s, x, b + 15, 14., false, 45, 1.17);
    }
    let y = c.height - 71;
    for i in 0..240 {
        c.rect(604 + i, y, 1, 17, (254. - i as f32 / 239. * 232.) as u8);
    }
    for (i, tick) in ["0.25x", "0.5x", "1x", "2x", "4x"].iter().enumerate() {
        c.centered(tick, 604 + i as i32 * 60, y + 41, 16., false, INK);
    }
    c.text("Throughput ratio vs. GoyGram", 878, y + 14, 18., false, INK);
    c
}

pub fn scatter<'f>(
    f: &'f Fonts,
    title: &str,
    sub: &str,
    series: &[(String, Vec<(f64, f64)>)],
) -> Canvas<'f> {
    let mut c = Canvas::new(f, 1470, 785);
    c.heading(title, sub);
    let (l, r, t, b) = (115, 1408, 204, 622);
    let max = series
        .iter()
        .flat_map(|(_, v)| v.iter().flat_map(|&(x, y)| [x, y]))
        .fold(1., f64::max)
        * 1.03;
    c.text("Total time to final reply (ms)", l, 173, 19., true, INK);
    for i in 0..=5 {
        let (x, y) = (l + (r - l) * i / 5, b - (b - t) * i / 5);
        let tick = number(max * f64::from(i) / 5.);
        c.line((x, t), (x, b), GRID, 1, 0);
        c.line((l, y), (r, y), GRID, 1, 0);
        c.centered(&tick, x, b + 27, 16., false, 65);
        c.text(
            &tick,
            l - 12 - c.measure(&tick, 16., false),
            y + 5,
            16.,
            false,
            65,
        );
    }
    for (i, (name, points)) in series.iter().enumerate() {
        let shade = PALETTE[i % 7];
        for &(x, y) in points {
            c.symbol(
                l + (x / max * f64::from(r - l)) as i32,
                b - (y / max * f64::from(b - t)) as i32,
                shade,
                i,
            );
        }
        let (x, y) = (90 + (i % 4) as i32 * 344, 721 + (i / 4) as i32 * 30);
        c.symbol(x, y - 5, shade, i);
        c.text(name, x + 16, y, 17., false, INK);
    }
    c.centered("Handshake time (ms)", (l + r) / 2, b + 62, 19., true, INK);
    c
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn title_subtitle_and_plot_are_separated() {
        let fonts = Fonts::load().unwrap();
        let mut canvas = Canvas::new(&fonts, 1470, 450);
        canvas.heading(
            "Fresh MTProto: multipart file transfer",
            "From TCP connect to acknowledgement of every chunk. Fixed 20 ms per reply.",
        );
        let marks = |y: usize| {
            canvas.pixels[y * 1470..(y + 1) * 1470]
                .iter()
                .any(|&x| x < 255)
        };
        assert!((15..78).any(marks));
        assert!((79..92).all(|y| !marks(y)));
        assert!((93..121).any(marks));
        assert!((123..137).all(|y| !marks(y)));
        assert!((138..450).all(|y| !marks(y)));
    }
}
