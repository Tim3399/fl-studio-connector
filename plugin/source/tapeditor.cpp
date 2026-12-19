// The small window of FLLink Tap. One VSTGUI view drawn by hand, so it looks the same on macOS and Windows.
//
//  ● Verbunden mit FLLink                  FLLink Tap
//  L ███████████████░░░░░░░░░|░░░░░  -12.4 dB
//  R ██████████████░░░░░░░░░░|░░░░░  -13.0 dB
//  Letzte Aufnahme
//  Takt 17-25 · 14.2 s · -14.3 LUFS · -1.0 dBTP
//  20261219-203011-004.wav
//
// The status light: red while recording, green when FLLink spoke within kContactSeconds (its heartbeat in
// <home>/FLLink/tap/status.json or a parameter change), grey otherwise. FLLink writes the latest recording
// into the same file, with the loudness it measured.
#include "tapeditor.h"

#include "public.sdk/source/vst/vstguieditor.h"
#include "vstgui/lib/cdrawcontext.h"
#include "vstgui/lib/cframe.h"
#include "vstgui/lib/cview.h"
#include "vstgui/lib/cvstguitimer.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>

namespace FLLink {
using namespace VSTGUI;

static constexpr double kContactSeconds = 30.0;
static constexpr CCoord kWidth = 360, kHeight = 150;

static std::filesystem::path statusFile ()
{
#ifdef _WIN32
	const char* home = std::getenv ("USERPROFILE");
#else
	const char* home = std::getenv ("HOME");
#endif
	return std::filesystem::path (home ? home : ".") / "FLLink" / "tap" / "status.json";
}

// The status file is small and written by FLLink itself, so a key lookup is enough: no JSON library.
static std::string field (const std::string& json, const char* key)
{
	std::string k = std::string ("\"") + key + "\"";
	size_t p = json.find (k);
	if (p == std::string::npos)
		return {};
	p = json.find (':', p + k.size ());
	if (p == std::string::npos)
		return {};
	p = json.find_first_not_of (" \t\r\n", p + 1);
	if (p == std::string::npos)
		return {};
	if (json[p] == '"')
	{
		size_t e = json.find ('"', p + 1);
		return e == std::string::npos ? std::string {} : json.substr (p + 1, e - p - 1);
	}
	size_t e = json.find_first_of (",}\r\n", p);
	return json.substr (p, e - p);
}

static double now ()
{
	using namespace std::chrono;
	return duration<double> (system_clock::now ().time_since_epoch ()).count ();
}

class TapView : public CView
{
public:
	TapView (TapState* s) : CView (CRect (0, 0, kWidth, kHeight)), state (s) {}

	// 30 times a second: meters; twice a second: the status file.
	void tick ()
	{
		double t = now ();
		for (int c = 0; c < 2; ++c)
		{
			float p = state->peak[c].exchange (0.f, std::memory_order_relaxed);
			double db = p > 1e-6f ? 20.0 * std::log10 (p) : -120.0;
			level[c] = std::max (db, level[c] - 1.2);          // falls 36 dB a second
			if (db >= hold[c] || t - holdTime[c] > 1.5)
			{
				hold[c] = db;
				holdTime[c] = t;
			}
		}
		if (t - lastRead > 0.5)
		{
			lastRead = t;
			readStatus ();
		}
		invalid ();
	}

	void draw (CDrawContext* dc) override
	{
		const CColor bg (32, 34, 38), dim (130, 134, 140), text (225, 228, 232), track (52, 55, 61);
		dc->setFillColor (bg);
		dc->drawRect (getViewSize (), kDrawFilled);
		CCoord x0 = getViewSize ().left, y0 = getViewSize ().top;

		// status light
		double contact = std::max (heartbeat, state->contact.load ());
		bool recording = state->recording.load ();
		bool connected = now () - contact < kContactSeconds;
		CColor led = recording ? CColor (230, 60, 50) : connected ? CColor (70, 200, 100) : CColor (110, 112, 118);
		const char* status = recording ? "Nimmt auf" : connected ? "Verbunden mit FLLink" : "Bereit";
		dc->setFillColor (led);
		dc->drawEllipse (CRect (x0 + 12, y0 + 13, x0 + 24, y0 + 25), kDrawFilled);
		dc->setFont (kNormalFont, 13);
		dc->setFontColor (text);
		dc->drawString (status, CRect (x0 + 32, y0 + 8, x0 + 260, y0 + 30), kLeftText);
		dc->setFont (kNormalFontSmall, 11);
		dc->setFontColor (dim);
		dc->drawString ("FLLink Tap", CRect (x0 + 240, y0 + 8, x0 + kWidth - 12, y0 + 30), kRightText);

		// meters, -60 to 0 dB
		for (int c = 0; c < 2; ++c)
		{
			CCoord y = y0 + 40 + c * 18;
			CRect bar (x0 + 28, y, x0 + 270, y + 12);
			dc->setFontColor (dim);
			dc->drawString (c ? "R" : "L", CRect (x0 + 12, y - 2, x0 + 26, y + 14), kLeftText);
			dc->setFillColor (track);
			dc->drawRect (bar, kDrawFilled);
			auto at = [&] (double db) { return bar.left + bar.getWidth () * std::clamp ((db + 60.0) / 60.0, 0.0, 1.0); };
			CRect fill = bar;
			fill.right = at (level[c]);
			dc->setFillColor (level[c] > -1.0 ? CColor (230, 60, 50) : level[c] > -6.0 ? CColor (230, 190, 60)
			                                                                           : CColor (70, 200, 100));
			if (fill.right > fill.left)
				dc->drawRect (fill, kDrawFilled);
			if (hold[c] > -60.0)
			{
				CCoord hx = at (hold[c]);
				dc->setFillColor (text);
				dc->drawRect (CRect (hx - 1, y, hx + 1, y + 12), kDrawFilled);
			}
			char buf[32];
			if (hold[c] > -60.0)
				std::snprintf (buf, sizeof buf, "%.1f dB", hold[c]);
			else
				std::snprintf (buf, sizeof buf, "-inf");
			dc->setFontColor (text);
			dc->drawString (buf, CRect (x0 + 276, y - 2, x0 + kWidth - 12, y + 14), kRightText);
		}

		// latest recording
		dc->setFontColor (dim);
		dc->drawString ("Letzte Aufnahme", CRect (x0 + 12, y0 + 82, x0 + kWidth - 12, y0 + 98), kLeftText);
		dc->setFontColor (text);
		std::string line1 = summary, line2 = file;
		if (line1.empty ())
		{
			long long frames = state->takeFrames.load ();
			double rate = state->takeRate.load ();
			if (frames > 0 && rate > 0)
			{
				char buf[64];
				std::snprintf (buf, sizeof buf, "%.1f s aufgenommen", frames / rate);
				line1 = buf;
			}
			else
				line1 = "noch keine";
		}
		dc->drawString (line1.c_str (), CRect (x0 + 12, y0 + 100, x0 + kWidth - 12, y0 + 116), kLeftText);
		dc->setFontColor (dim);
		dc->drawString (line2.c_str (), CRect (x0 + 12, y0 + 118, x0 + kWidth - 12, y0 + 134), kLeftText);
		setDirty (false);
	}

private:
	void readStatus ()
	{
		std::ifstream f (statusFile (), std::ios::binary);
		if (!f)
			return;
		std::stringstream ss;
		ss << f.rdbuf ();
		std::string json = ss.str ();
		heartbeat = std::atof (field (json, "time").c_str ());
		size_t last = json.find ("\"last\"");
		if (last == std::string::npos)
			return;
		std::string part = json.substr (last);
		std::string where = field (part, "where"), seconds = field (part, "seconds");
		std::string lufs = field (part, "lufs"), peak = field (part, "true_peak_db");
		std::string s = where;
		auto add = [&] (const std::string& v, const char* unit) {
			if (v.empty () || v == "null")
				return;
			if (!s.empty ())
				s += "  \xC2\xB7  ";                          // middle dot
			s += v + unit;
		};
		add (seconds, " s");
		add (lufs, " LUFS");
		add (peak, " dBTP");
		summary = s;
		file = field (part, "file");
	}

	TapState* state;
	double level[2] {-120, -120}, hold[2] {-120, -120}, holdTime[2] {0, 0};
	double heartbeat = 0, lastRead = 0;
	std::string summary, file;
};

class TapEditor : public Steinberg::Vst::VSTGUIEditor
{
public:
	TapEditor (void* controller, TapState* s) : VSTGUIEditor (controller, &size), state (s) {}

	bool PLUGIN_API open (void* parent, const PlatformType& platformType) override
	{
		if (frame)
			return false;
		frame = new CFrame (CRect (0, 0, kWidth, kHeight), this);
		auto* v = new TapView (state);
		frame->addView (v);
		frame->open (parent, platformType);
		timer = makeOwned<CVSTGUITimer> ([v] (CVSTGUITimer*) { v->tick (); }, 33);
		return true;
	}

	void PLUGIN_API close () override
	{
		timer = nullptr;
		if (frame)
		{
			frame->forget ();
			frame = nullptr;
		}
	}

private:
	static inline Steinberg::ViewRect size {0, 0, (Steinberg::int32)kWidth, (Steinberg::int32)kHeight};
	TapState* state;
	SharedPointer<CVSTGUITimer> timer;
};

Steinberg::IPlugView* createEditor (void* controller, TapState* state)
{
	return new TapEditor (controller, state);
}

} // namespace FLLink
