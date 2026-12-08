// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// DM-32UV display: 240x320 ST7789-class TFT on the SoC's i8080 LCD controller, backlight on GPIO 0x0F / PWM0
// (docs/spec/hardware-dm32.md 3.6, 3.10, 7). Full resolution in 16 colors: the core's frame buffer holds a palette
// index per pixel, and each row goes out as RGB565 through the palette. With GFX_FB_SAFE_AREA (board.mk) the frame
// buffer holds only the safe area inside the bezel's insets (220 x 310, 33.3 KB instead of the panel's 37.5 KB;
// RGB565 would take 150 KB): its rows go to that window of the panel, and the insets are filled with the background
// color whenever it changes (hal_display_t fb_safe_area).
//
// The LCD data lines DB0-DB4 are also the keypad rows. Every LCD burst holds dm32_lcdbus_lock() and hands the bus
// pins to the controller itself, so the key scan may leave them as GPIOs when it unlocks.
#include "dm32.h"
#include "config.h"
#include "pins.h"
#include "platform.h"
#include "hal_time.h"
#include "display/st7789/st7789.h"

#define LCDC_CMD		REG32(LCDC_BASE + 0x00)	// write: command byte (RS low)
#define LCDC_DATA		REG32(LCDC_BASE + 0x04)	// write: data byte (RS high)
#define LCDC_CFG		REG32(LCDC_BASE + 0x10)
#define LCDC_EN			REG32(LCDC_BASE + 0x28)	// b0 enable, b1 ready
#define LCDC_CFG_VALUE		0x303u
#define LCDC_PINS_MASK		0xFFF80107u		// IO_DIPLEX2 &= this: CS, RS, WR, DB0-DB7 to the controller

#define PANEL_W			240u
#define PANEL_H			320u
#define SAFE_W			(PANEL_W - CONFIG_DISPLAY_INSET_LEFT - CONFIG_DISPLAY_INSET_RIGHT)
#define SAFE_H			(PANEL_H - CONFIG_DISPLAY_INSET_TOP - CONFIG_DISPLAY_INSET_BOTTOM)
#if GFX_FB_SAFE_AREA
// config.mk sizes the frame buffer from the same insets; this catches the two drifting apart
_Static_assert((SAFE_W + 1u) / 2u * SAFE_H <= GFX_FB_BYTES, "the safe area's frame buffer exceeds GFX_FB_BYTES");
#endif

static bool ready;

// The port needed a few cycles after each byte (3.10)
static inline void byte_gap(void)
{
	for (volatile uint32_t i = 0; i < 4; i++) {
	}
}

// Open25 (dev48rw): the same gap for the pixel bytes, which are nearly all of a redraw. byte_gap's loop counts in RAM
// and cost most of the 130 ms a full menu took to send; these are 24 plain cycles (143 ns at 168 MHz), over twice the
// panel's 66 ns write cycle
static inline __attribute__((always_inline)) void pixel_gap(void)
{
	__asm volatile(".rept 24\n\tnop\n\t.endr");
}

static void lcd_pins(void)
{
	uint32_t s = hrc_irq_save();
	IO_DIPLEX2 &= LCDC_PINS_MASK;
	hrc_irq_restore(s);
}

static void bus_begin(void)
{
	dm32_lcdbus_lock();
	lcd_pins();
}

static void bus_end(void)
{
	byte_gap();
	dm32_lcdbus_unlock();
}

static void bus_cmd(uint8_t c)
{
	LCDC_CMD = c;
	byte_gap();
}

static void bus_data(const uint8_t *d, uint32_t n)
{
	for (uint32_t i = 0; i < n; i++) {
		LCDC_DATA = d[i];
		byte_gap();
	}
}

static void bus_pixels(const uint16_t *px, uint32_t n)
{
	for (uint32_t i = 0; i < n; i++) {
		uint32_t c = px[i];
		LCDC_DATA = c >> 8;
		pixel_gap();
		LCDC_DATA = c & 0xFFu;
		pixel_gap();
	}
}

static void bus_reset(bool level)
{
	hrc_pin_write(PIN_LCD_RESET, level);
}

static const st7789_bus_t bus = {
	.begin = bus_begin,
	.end = bus_end,
	.cmd = bus_cmd,
	.data = bus_data,
	.pixels = bus_pixels,
	.reset = bus_reset,
	.delay_ms = hal_delay_ms,
};

// Portrait, turned 180 degrees as the stock firmware sets it (MADCTL 0xC0); swap for 0x00 if the picture is upside down
static const st7789_t panel = {
	.bus = &bus,
	.width = PANEL_W,
	.height = PANEL_H,
	.madctl = 0xC0,
	.invert = true,
	.scale = 1,
};

static void lcdc_init(void)
{
	hrc_pin_out(PIN_LCD_RD, true);
	hrc_pin_out(PIN_LCD_RESET, true);
	LCDC_CFG = LCDC_CFG_VALUE;
	LCDC_EN |= 1u;
	for (uint32_t n = 100000; n != 0 && (LCDC_EN & 2u) == 0; n--) {
	}
}

static void set_backlight(uint8_t percent)
{
	hrc_backlight(percent);
}

static void init(void)
{
	lcdc_init();
	st7789_init(&panel);
	ready = true;
}

// Open25 (dev48rw): a redraw goes out in bands of this many rows, the LCD bus let go in between. The keypad's rows are
// LCD data lines, so one long burst kept the input task (the keys and PTT) waiting until the whole screen was sent
#define FLUSH_ROWS	16u

static void flush(const void *fb, const uint16_t *palette, uint16_t y0, uint16_t y1)
{
	if (!ready || fb == NULL) {
		return;
	}
#if GFX_FB_SAFE_AREA
	for (uint32_t y = y0; y < y1; y += FLUSH_ROWS) {
		uint32_t end = y + FLUSH_ROWS < y1 ? y + FLUSH_ROWS : y1;
		st7789_write_window_indexed(&panel, (const uint8_t *)fb, palette, CONFIG_DISPLAY_INSET_LEFT,
					    CONFIG_DISPLAY_INSET_TOP, SAFE_W, (uint16_t)y, (uint16_t)end);
	}
#else
	st7789_write_rows_indexed(&panel, (const uint8_t *)fb, palette, y0, y1);
#endif
}

#if GFX_FB_SAFE_AREA
// The four insets in the background color: the strips above and below the safe area across the whole width, then the
// two beside it (st7789_fill skips an empty one)
static void fill_insets(uint16_t color)
{
	if (!ready) {
		return;
	}
	const uint16_t l = CONFIG_DISPLAY_INSET_LEFT, t = CONFIG_DISPLAY_INSET_TOP;
	st7789_fill(&panel, 0, 0, PANEL_W, t, color);
	st7789_fill(&panel, 0, (uint16_t)(t + SAFE_H), PANEL_W, PANEL_H, color);
	st7789_fill(&panel, 0, t, l, (uint16_t)(t + SAFE_H), color);
	st7789_fill(&panel, (uint16_t)(l + SAFE_W), t, PANEL_W, (uint16_t)(t + SAFE_H), color);
}
#endif

const hal_display_t dm32_display = {
	.inset_top = CONFIG_DISPLAY_INSET_TOP, .inset_bottom = CONFIG_DISPLAY_INSET_BOTTOM,
	.inset_left = CONFIG_DISPLAY_INSET_LEFT, .inset_right = CONFIG_DISPLAY_INSET_RIGHT,
	.width = PANEL_W,
	.height = PANEL_H,
	.bpp = 4,
#if GFX_FB_SAFE_AREA
	.fb_safe_area = true,
	.fill_insets = fill_insets,
#endif
	.init = init,
	.flush_indexed = flush,
	.set_backlight = set_backlight,
};
