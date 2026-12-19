// The small window of FLLink Tap. One VSTGUI view drawn by hand, so it looks the same on macOS and Windows.
//
//  ● Verbunden mit FLLink                  FLLink Tap
//  L ███████████████░░░░░░░░░|░░░░░  -12.4 dB
//  R ██████████████░░░░░░░░░░|░░░░░  -13.0 dB
//  Letzte Aufnahme
//  Takt 17-25 · 14.2 s · -14.3 LUFS · -1.0 dBTP
//  20261219-203011-004.wav
//  ● Connector läuft                [Connector starten]
//
// The status light: red while recording, green when FLLink spoke within kContactSeconds (its heartbeat in
// <home>/FLLink/tap/status.json or a parameter change), grey otherwise. FLLink writes the latest recording
// into the same file, with the loudness it measured.
//
// The bottom row shows whether `fllink connect` runs (its heartbeat in <home>/FLLink/tap/connector.json). When it does
// not, a button opens <home>/FLLink/connect.command (macOS, opens in Terminal) or connect.cmd (Windows), which
// FLLink writes; so the plug-in starts the connector in its own window without knowing any program path.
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
#include <thread>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <shellapi.h>
#pragma comment(lib, "shell32.lib")
#else
#include <spawn.h>
#include <sys/wait.h>
extern char** environ;
#endif

namespace FLLink {
using namespace VSTGUI;

static constexpr double kContactSeconds = 30.0;
static constexpr double kConnectorSeconds = 5.0;   // the connector writes its heartbeat every second
static constexpr CCoord kWidth = 360, kHeight = 176;

static std::filesystem::path fllinkDir ()
{
#ifdef _WIN32
	const wchar_t* home = _wgetenv (L"USERPROFILE");
	return std::filesystem::path (home ? home : L".") / "FLLink";
#else
	const char* home = std::getenv ("HOME");
	return std::filesystem::path (home ? home : ".") / "FLLink";
#endif
}

static std::filesystem::path statusFile () { return fllinkDir () / "tap" / "status.json"; }
static std::filesystem::path connectorFile () { return fllinkDir () / "tap" / "connector.json"; }

static std::filesystem::path launcherFile ()
{
#ifdef _WIN32
	return fllinkDir () / "connect.cmd";
#else
	return fllinkDir () / "connect.command";
#endif
}

// Opens the launcher FLLink wrote, in its own window, detached from FL.
static bool startConnector ()
{
	std::filesystem::path file = launcherFile ();
	std::error_code ec;
	if (!std::filesystem::exists (file, ec))
		return false;
#ifdef _WIN32
	auto r = (INT_PTR)ShellExecuteW (nullptr, L"open", file.c_str (), nullptr, fllinkDir ().c_str (), SW_SHOWNORMAL);
	return r > 32;
#else
	std::string path = file.string ();
	const char* argv[] = {"/usr/bin/open", path.c_str (), nullptr};
	pid_t pid = 0;
	if (posix_spawn (&pid, "/usr/bin/open", nullptr, nullptr, const_cast<char* const*> (argv), environ) != 0)
		return false;
	std::thread ([pid] { int status = 0; waitpid (pid, &status, 0); }).detach ();   // `open` returns at once
	return true;
#endif
}

static std::string readFile (const std::filesystem::path& p)
{
	std::ifstream f (p, std::ios::binary);
	if (!f)
		return {};
	std::stringstream ss;
	ss << f.rdbuf ();
	return ss.str ();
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

		// connector row
		double t = now ();
		bool running = t - connectorBeat < kConnectorSeconds;
		bool starting = !running && t - startedAt < 15.0;
		dc->setFillColor (track);
		dc->drawRect (CRect (x0, y0 + 142, x0 + kWidth, y0 + 143), kDrawFilled);
		dc->setFillColor (running ? CColor (70, 200, 100) : starting ? CColor (230, 190, 60) : CColor (110, 112, 118));
		dc->drawEllipse (CRect (x0 + 14, y0 + 155, x0 + 22, y0 + 163), kDrawFilled);
		dc->setFont (kNormalFontSmall, 11);
		dc->setFontColor (running ? text : dim);
		const char* label = running ? "Connector l\xC3\xA4uft" : starting ? "Connector startet \xE2\x80\xA6"
		                                                              : "Connector aus";
		dc->drawString (label, CRect (x0 + 30, y0 + 150, x0 + 200, y0 + 168), kLeftText);
		button = CRect ();
		if (!running && !starting)
		{
			if (launcherReady)
			{
				button = CRect (x0 + kWidth - 136, y0 + 149, x0 + kWidth - 12, y0 + 169);
				dc->setFillColor (hover ? CColor (78, 82, 90) : CColor (62, 66, 73));
				dc->drawRect (button, kDrawFilled);
				dc->setFontColor (text);
				dc->drawString ("Connector starten", button, kCenterText);
			}
			else
			{
				dc->setFontColor (dim);
				dc->drawString ("fllink install ausf\xC3\xBChren", CRect (x0 + 150, y0 + 150, x0 + kWidth - 12, y0 + 168),
				                kRightText);
			}
		}
		setDirty (false);
	}

	void onMouseDownEvent (MouseDownEvent& event) override
	{
		if (!button.isEmpty () && button.pointInside (event.mousePosition) && event.buttonState.isLeft ())
		{
			if (startConnector ())
				startedAt = now ();
			invalid ();
			event.consumed = true;
		}
	}

	void onMouseMoveEvent (MouseMoveEvent& event) override
	{
		bool over = !button.isEmpty () && button.pointInside (event.mousePosition);
		if (over != hover)
		{
			hover = over;
			invalid ();
		}
	}

private:
	void readStatus ()
	{
		std::string beat = readFile (connectorFile ());
		connectorBeat = beat.empty () ? 0 : std::atof (field (beat, "time").c_str ());
		std::error_code ec;
		launcherReady = std::filesystem::exists (launcherFile (), ec);
		std::string json = readFile (statusFile ());
		if (json.empty ())
			return;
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
	double heartbeat = 0, lastRead = 0, connectorBeat = 0, startedAt = 0;
	bool launcherReady = false, hover = false;
	CRect button;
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
