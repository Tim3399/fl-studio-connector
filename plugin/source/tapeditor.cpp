// The window of FLLink Tap. One VSTGUI view drawn by hand, so it looks the same on macOS and Windows.
//
//  ● Connected to FLLink                                FLLink Tap 0.6.0
//  ▶ Playing · Bar 17.3 · 124.00 BPM · 4/4 · 48.0 kHz · Buffer 512
//  L ███████████████░░░░░░░░░|░░░░░                         -12.4 dB
//  R ██████████████░░░░░░░░░░|░░░░░                         -13.0 dB
//   -60      -36          -18        -6  0
//  [ LUFS short | LUFS mom. | Peak max | Correlation | Clips ]   click: reset peak and clips
//  Job · 1 waiting · 14 done
//  ▶ Bass EQ  · 0:12                 (or ✓/▲ the last job with its duration)
//  Last recording
//  Bars 17-25 · 14.2 s · -14.3 LUFS · -1.0 dBTP
//  20261219-203011-004.wav
//  ▲ Tap is in slot 7 of Master, not the last
//  ● Connector running · 0.6.0                      [Start connector]
//
// Layout and colors follow Apple's Human Interface Guidelines: system colors (dark), text contrast of at least 4.5:1,
// 13 pt text with 11 pt as the smallest, 28 pt buttons, and every state shown by a shape and a word, not color alone.
//
// Sources: <home>/FLLink/tap/status.json (FLLink: heartbeat "time", the latest recording "last", the slot check
// "slot") and <home>/FLLink/tap/connector.json (`fllink connect`: heartbeat "time", "version", the running "job",
// "queue", "done" and the "last" job). Transport, meters and loudness come from the audio thread (TapState).
//
// While FLLink presses keys or records ("busy" in status.json, from tap.busy), an orange card covers the lower half:
// "FLLink is working", what it does and the time left. It never takes the keyboard focus.
//
// When the connector does not run, a button opens <home>/FLLink/connect.command (macOS, opens in Terminal) or
// connect.cmd (Windows), which FLLink writes; so the plug-in starts the connector without knowing any program path.
#include "tapeditor.h"

#ifndef FLLINK_BUILD_STR
#define FLLINK_BUILD_STR "dev"
#endif

#include "public.sdk/source/vst/vstguieditor.h"
#include "vstgui/lib/cdrawcontext.h"
#include "vstgui/lib/cframe.h"
#include "vstgui/lib/cview.h"
#include "vstgui/lib/cvstguitimer.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "ole32.lib")
#else
#include <pwd.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace FLLink {
using namespace VSTGUI;

static constexpr double kContactSeconds = 30.0;
static constexpr double kBusyLimit = 600.0;        // tap.UNKNOWN_LIMIT: a warning without an end ends after this
static constexpr double kDoneSeconds = 600.0;      // the "Done" card goes away by itself after this
static constexpr double kConnectorSeconds = 5.0;   // the connector writes its heartbeat every second
static constexpr CCoord kWidth = 480, kHeight = 368;

std::filesystem::path fllinkHome ()
{
	std::filesystem::path home (".");
#ifdef _WIN32
	PWSTR profile = nullptr;
	if (SUCCEEDED (SHGetKnownFolderPath (FOLDERID_Profile, KF_FLAG_DEFAULT, nullptr, &profile)))
		home = profile;
	CoTaskMemFree (profile);
#else
	std::vector<char> buffer (16384);
	passwd entry {};
	passwd* found = nullptr;
	if (getpwuid_r (getuid (), &entry, buffer.data (), buffer.size (), &found) == 0 && found && found->pw_dir)
		home = found->pw_dir;
#endif
	return home / "FLLink";
}

static std::filesystem::path fllinkDir () { return fllinkHome (); }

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

// The launcher without a window (Tim: no terminal); its connector ends when no tap is left (--with-tap).
static std::filesystem::path hiddenLauncherFile ()
{
#ifdef _WIN32
	return fllinkDir () / "connect-hidden.cmd";
#else
	return fllinkDir () / "connect-hidden.sh";
#endif
}

// Starts the connector detached from FL: without a window if FLLink wrote the hidden launcher, else the visible one.
static bool startConnector ()
{
	std::error_code ec;
	std::filesystem::path hidden = hiddenLauncherFile ();
	if (std::filesystem::exists (hidden, ec))
	{
#ifdef _WIN32
		auto r = (INT_PTR)ShellExecuteW (nullptr, L"open", hidden.c_str (), nullptr, fllinkDir ().c_str (), SW_HIDE);
		return r > 32;
#else
		// sh starts the launcher in the background with nohup and returns: FL quitting does not end it, the
		// connector ends itself when no tap is left.
		std::string cmd = "nohup '" + hidden.string () + "' >/dev/null 2>&1 &";
		const char* argv[] = {"/bin/sh", "-c", cmd.c_str (), nullptr};
		pid_t pid = 0;
		if (posix_spawn (&pid, "/bin/sh", nullptr, nullptr, const_cast<char* const*> (argv), environ) != 0)
			return false;
		std::thread ([pid] { int status = 0; waitpid (pid, &status, 0); }).detach ();
		return true;
#endif
	}
	std::filesystem::path file = launcherFile ();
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

// ---- reading FLLink's small JSON files ----
// No JSON library: the files are small, flat and written by FLLink. Strings are decoded fully (\" \\ \n \uXXXX with
// surrogate pairs), because FLLink writes job purposes and file names as they are, quotes and umlauts included.

static size_t skipSpace (const std::string& s, size_t p)
{
	while (p < s.size () && (s[p] == ' ' || s[p] == '\t' || s[p] == '\r' || s[p] == '\n'))
		++p;
	return p;
}

static void putUtf8 (std::string& out, unsigned cp)
{
	if (cp < 0x80)
		out += (char)cp;
	else if (cp < 0x800)
		out += (char)(0xC0 | (cp >> 6)), out += (char)(0x80 | (cp & 0x3F));
	else if (cp < 0x10000)
		out += (char)(0xE0 | (cp >> 12)), out += (char)(0x80 | ((cp >> 6) & 0x3F)), out += (char)(0x80 | (cp & 0x3F));
	else
		out += (char)(0xF0 | (cp >> 18)), out += (char)(0x80 | ((cp >> 12) & 0x3F)),
		    out += (char)(0x80 | ((cp >> 6) & 0x3F)), out += (char)(0x80 | (cp & 0x3F));
}

// Decodes the string starting at the quote at p; returns the index after its closing quote (npos if broken).
static size_t readString (const std::string& s, size_t p, std::string& out)
{
	out.clear ();
	auto hex4 = [&] (size_t at, unsigned& v) {
		if (at + 4 > s.size ())
			return false;
		v = 0;
		for (size_t i = at; i < at + 4; ++i)
		{
			char c = s[i];
			v = v * 16 + (c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : 99);
			if (v > 0xFFFF)
				return false;
		}
		return true;
	};
	size_t i = p + 1;                                              // a cursor, moved by what each character needs
	while (i < s.size ())
	{
		char c = s[i++];
		if (c == '"')
			return i;
		if (c != '\\')
		{
			out += c;
			continue;
		}
		if (i >= s.size ())
			break;
		char esc = s[i++];
		switch (esc)
		{
			case 'n': out += '\n'; break;
			case 't': out += '\t'; break;
			case 'r': case 'b': case 'f': break;
			case 'u':
			{
				unsigned cp;
				if (!hex4 (i, cp))
					return std::string::npos;
				i += 4;
				unsigned lo;
				if (cp >= 0xD800 && cp < 0xDC00 && i + 1 < s.size () && s[i] == '\\' && s[i + 1] == 'u' &&
				    hex4 (i + 2, lo) && lo >= 0xDC00 && lo < 0xE000)
				{
					cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
					i += 6;
				}
				putUtf8 (out, cp);
				break;
			}
			default: out += esc;          // \" \\ \/
		}
	}
	return std::string::npos;
}

// Index after the value starting at p: a string, an object or array (nested, strings respected) or a bare word.
static size_t skipValue (const std::string& s, size_t p)
{
	std::string tmp;
	if (p >= s.size ())
		return std::string::npos;
	if (s[p] == '"')
		return readString (s, p, tmp);
	if (s[p] == '{' || s[p] == '[')
	{
		int depth = 0;
		size_t i = p;
		while (i < s.size ())
		{
			char c = s[i];
			if (c == '"')
			{
				i = readString (s, i, tmp);                         // index after the string
				if (i == std::string::npos)
					return i;
				continue;
			}
			if (c == '{' || c == '[')
				++depth;
			else if ((c == '}' || c == ']') && --depth == 0)
				return i + 1;
			++i;
		}
		return std::string::npos;
	}
	size_t e = s.find_first_of (",}] \t\r\n", p);
	return e == std::string::npos ? s.size () : e;
}

// The raw value of a top-level key of the object in json ("" if missing). Strings come back decoded, objects raw.
static std::string field (const std::string& json, const char* key)
{
	size_t p = skipSpace (json, 0);
	if (p >= json.size () || json[p] != '{')
		return {};
	p = skipSpace (json, p + 1);
	std::string name, value;
	while (p < json.size () && json[p] == '"')
	{
		p = readString (json, p, name);
		if (p == std::string::npos)
			return {};
		p = skipSpace (json, p);
		if (p >= json.size () || json[p] != ':')
			return {};
		p = skipSpace (json, p + 1);
		size_t e = skipValue (json, p);
		if (e == std::string::npos)
			return {};
		if (name == key)
		{
			if (json[p] == '"')
			{
				readString (json, p, value);
				return value;
			}
			value = json.substr (p, e - p);
			return value == "null" ? std::string {} : value;
		}
		p = skipSpace (json, e);
		if (p < json.size () && json[p] == ',')
			p = skipSpace (json, p + 1);
	}
	return {};
}

static double number (const std::string& json, const char* key, double fallback = NAN)
{
	std::string v = field (json, key);
	if (v.empty ())
		return fallback;
	char* end = nullptr;
	double d = std::strtod (v.c_str (), &end);
	return end == v.c_str () ? fallback : d;
}

static double now ()
{
	using namespace std::chrono;
	return duration<double> (system_clock::now ().time_since_epoch ()).count ();
}

// Two time stamps name the same event: one is a copy of the other. Events are milliseconds apart at least.
static bool sameTime (double a, double b)
{
	return std::fabs (a - b) < 1e-6;
}

static std::filesystem::path aliveFile (const void* id)
{
#ifdef _WIN32
	unsigned long pid = GetCurrentProcessId ();
#else
	unsigned long pid = (unsigned long)getpid ();
#endif
	return fllinkDir () / "tap" / "alive" / (std::to_string (pid) + "-" + std::to_string ((uintptr_t)id) + ".txt");
}

void markAlive (const void* id)
{
	std::filesystem::path f = aliveFile (id);
	std::error_code ec;
	std::filesystem::create_directories (f.parent_path (), ec);
	std::ofstream out (f, std::ios::binary | std::ios::trunc);
	out << std::fixed << now ();
}

void markGone (const void* id)
{
	std::error_code ec;
	std::filesystem::remove (aliveFile (id), ec);
}

bool keepConnectorRunning ()
{
	double t = now ();
	if (t - number (readFile (connectorFile ()), "time", 0.0) < 10.0)
		return false;                                              // it runs
	if (readFile (fllinkDir () / "tap" / "settings.json").find ("\"start_connector\": false") != std::string::npos)
		return false;
	std::filesystem::path mark = fllinkDir () / "tap" / "autostart.txt";
	if (t - number ("{\"t\": " + readFile (mark) + "}", "t", 0.0) < 60.0)
		return false;                                              // another tap (or this one) just tried
	std::error_code ec;
	if (!std::filesystem::exists (launcherFile (), ec))
		return false;                                              // FLLink was never installed for this user
	std::filesystem::create_directories (mark.parent_path (), ec);
	{
		std::ofstream f (mark, std::ios::binary | std::ios::trunc);
		f << std::fixed << t;
	}
	return startConnector ();
}

// ---- look: one dark theme, Apple system colors (dark appearance) from the Human Interface Guidelines ----
// https://developer.apple.com/design/human-interface-guidelines/color (system colors, gray (6)/(5)/(4) dark).
// Contrast against the background (WCAG, as the HIG asks): label 17:1, secondary label 5.9:1, every status color
// above 4.5:1. Button text is semibold, so 3:1 suffices (HIG Accessibility, contrast table).
namespace Theme {
static const CColor background (28, 28, 30);     // gray (6)
static const CColor card (44, 44, 46);           // gray (5)
static const CColor control (58, 58, 60);        // gray (4): meter track, button
static const CColor controlHover (72, 72, 74);
static const CColor separator (56, 56, 58);
static const CColor label (255, 255, 255);
static const CColor secondary (152, 152, 159);
static const CColor green (48, 209, 88);
static const CColor yellow (255, 214, 0);
static const CColor orange (255, 146, 48);
static const CColor red (255, 66, 69);
static const CColor blue (0, 145, 255);
static const CColor gray (142, 142, 147);
} // namespace Theme

// HIG Accessibility: macOS default text 13 pt, minimum 10 pt; controls at least 20 pt, by default 28 pt.
static constexpr CCoord kBody = 13, kSmall = 11, kMargin = 16, kButtonHeight = 28;

static SharedPointer<CFontDesc> monoFont (CCoord size, int32_t style = 0)
{
#ifdef _WIN32
	return makeOwned<CFontDesc> ("Consolas", size, style);
#else
	return makeOwned<CFontDesc> ("Menlo", size, style);
#endif
}

static std::string format (const char* fmt, ...)
{
	char buf[256];
	va_list args;
	va_start (args, fmt);
	std::vsnprintf (buf, sizeof buf, fmt, args);
	va_end (args);
	return buf;
}

static std::string ago (double seconds)
{
	if (seconds < 60)
		return "just now";
	if (seconds < 3600)
		return format ("%d min ago", (int)(seconds / 60));
	return format ("%d h ago", (int)(seconds / 3600));
}

static std::string clock (double seconds)
{
	int s = (int)seconds;
	return s >= 3600 ? format ("%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60) : format ("%d:%02d", s / 60, s % 60);
}

class TapView : public CView
{
public:
	TapView (TapState* s) : CView (CRect (0, 0, kWidth, kHeight)), state (s), mono (monoFont (kBody)),
	                        monoSmall (monoFont (kSmall)) {}

	// 30 times a second: meters; twice a second: the status files.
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
			maxPeak = std::max (maxPeak, db);
		}
		float k = state->correlation.load (std::memory_order_relaxed);
		if (k <= 1.5f)
			correlation = correlation > 1.5 ? k : correlation * 0.85 + k * 0.15;   // smooth, about 0.2 s
		else
			correlation = 2.0;
		if (t - lastRead > 0.5)
		{
			lastRead = t;
			readStatus ();
		}
		invalid ();
	}

	void draw (CDrawContext* dc) override
	{
		const CRect all = getViewSize ();
		x0 = all.left;
		y0 = all.top;
		const double t = now ();
		dc->setFillColor (Theme::background);
		dc->drawRect (all, kDrawFilled);
		CCoord right = x0 + kWidth - kMargin;

		// header: state with a distinct shape per state, so it never depends on color alone (HIG Color)
		double contact = std::max (heartbeat, state->contact.load ());
		bool recording = state->recording.load ();
		bool connected = t - contact < kContactSeconds || connectorUp;   // FL spoke lately, or `fllink connect` runs
		std::string headline;
		CColor stateColor;
		int shape;                                                 // 0 circle, 1 square, 2 ring
		if (recording)
		{
			double rate = state->rate.load ();
			headline = "Recording";
			if (rate > 0)
				headline += "  " + clock (state->recFrames.load () / rate);
			stateColor = Theme::red, shape = 1;
		}
		else if (connected)
			headline = "Connected to FLLink", stateColor = Theme::green, shape = 0;
		else
			headline = "Ready, FLLink not connected", stateColor = Theme::gray, shape = 2;
		symbol (dc, shape, stateColor, CRect (x0 + kMargin, y0 + 18, x0 + kMargin + 12, y0 + 30));
		dc->setFont (kSystemFont, kBody, kBoldFace);
		dc->setFontColor (Theme::label);
		dc->drawString (headline.c_str (), CRect (x0 + kMargin + 20, y0 + 14, right - 120, y0 + 34), kLeftText);
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		dc->drawString ("FLLink Tap " FLLINK_VERSION_STR " \xC2\xB7 " FLLINK_BUILD_STR, CRect (right - 180, y0 + 14, right, y0 + 34),
		                kRightText);

		// transport, from FL's process context
		std::string transport = state->playing.load () ? "\xE2\x96\xB6  Playing" : "\xE2\x96\xA0  Stopped";
		double ppq = state->ppq.load (), bar0 = state->barStart.load (), tempo = state->tempo.load ();
		int num = state->sigNum.load (), den = state->sigDen.load ();
		std::string position;
		if (ppq >= 0 && num > 0 && den > 0)
		{
			double barLen = 4.0 * num / den, beatLen = 4.0 / den;
			double start = bar0 >= 0 ? bar0 : std::floor (ppq / barLen) * barLen;
			int bar = (int)std::floor (start / barLen + 1e-6) + 1;
			int beat = (int)std::floor ((ppq - start) / beatLen + 1e-6) + 1;
			position = format ("Bar %d.%d", bar, std::clamp (beat, 1, num));
		}
		std::vector<std::string> parts {transport};
		if (!position.empty ())
			parts.push_back (position);
		if (tempo > 0)
			parts.push_back (format ("%.2f BPM", tempo));
		if (num > 0 && den > 0)
			parts.push_back (format ("%d/%d", num, den));
		double rate = state->rate.load ();
		if (rate > 0)
			parts.push_back (format ("%.1f kHz", rate / 1000.0));
		if (state->maxBlock.load () > 0)
			parts.push_back (format ("Buffer %d", state->maxBlock.load ()));
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		dc->drawString (join (parts).c_str (), CRect (x0 + kMargin, y0 + 38, right, y0 + 54), kLeftText);

		// meters, -60 to 0 dB, with marks at -18, -6 and -1 dB so levels read without color
		CCoord barLeft = x0 + kMargin + 18, barRight = right - 76;
		auto at = [&] (double db) { return barLeft + (barRight - barLeft) * std::clamp ((db + 60.0) / 60.0, 0.0, 1.0); };
		for (int c = 0; c < 2; ++c)
		{
			CCoord y = y0 + 66 + c * 18;
			CRect bar (barLeft, y, barRight, y + 10);
			dc->setFont (kSystemFont, kSmall);
			dc->setFontColor (Theme::secondary);
			dc->drawString (c ? "R" : "L", CRect (x0 + kMargin, y - 3, barLeft, y + 13), kLeftText);
			rounded (dc, bar, 3, Theme::control);
			CRect fill = bar;
			fill.right = at (level[c]);
			if (fill.right > fill.left + 1)
				rounded (dc, fill, 3, level[c] > -1.0 ? Theme::red : level[c] > -6.0 ? Theme::yellow : Theme::green);
			if (hold[c] > -60.0)
			{
				CCoord hx = at (hold[c]);
				dc->setFillColor (Theme::label);
				dc->drawRect (CRect (hx - 1, y - 1, hx + 1, y + 11), kDrawFilled);
			}
			dc->setFont (mono, kBody);
			dc->setFontColor (Theme::label);
			std::string v = hold[c] > -60.0 ? format ("%.1f dB", hold[c]) : "-\xE2\x88\x9E dB";
			dc->drawString (v.c_str (), CRect (barRight + 6, y - 4, right, y + 14), kRightText);
		}
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		for (int db : {-60, -36, -18, -6, -1, 0})
		{
			CCoord x = at (db);
			dc->setFillColor (Theme::secondary);
			dc->drawRect (CRect (x - 0.5, y0 + 98, x + 0.5, y0 + 102), kDrawFilled);
			if (db == -1)
				continue;                                          // too close to 0 for a label
			std::string label = std::to_string (db);
			dc->drawString (label.c_str (), CRect (x - 16, y0 + 102, x + 16, y0 + 116), kCenterText);
		}

		// loudness card: four values with their labels, values in a fixed-width font so digits do not jump
		CRect card (x0 + kMargin, y0 + 124, right, y0 + 170);
		rounded (dc, card, 8, Theme::card);
		double shortTerm = state->lufs (TapState::kBlocks), momentary = state->lufs (4);
		int clips = state->clips.load ();
		struct Cell { const char* label; std::string value; CColor color; };
		Cell cells[] = {
		    {"LUFS short", shortTerm > -70 ? format ("%.1f", shortTerm) : "\xE2\x80\x93", Theme::label},
		    {"LUFS mom.", momentary > -70 ? format ("%.1f", momentary) : "\xE2\x80\x93", Theme::label},
		    {"Peak max", maxPeak > -60 ? format ("%.1f dB", maxPeak) : "\xE2\x80\x93",
		     maxPeak >= 0 ? Theme::red : Theme::label},
		    {"Correlation", correlation <= 1.5 ? format ("%+.2f", correlation) : "\xE2\x80\x93",
		     correlation < 0 ? Theme::orange : Theme::label},
		    {"Clips", clips ? format ("\xE2\x96\xB2 %d", clips) : "0", clips ? Theme::red : Theme::label},
		};
		const int n = sizeof cells / sizeof cells[0];
		CCoord w = card.getWidth () / n;
		for (int i = 0; i < n; ++i)
		{
			CRect cell (card.left + i * w, card.top, card.left + (i + 1) * w, card.bottom);
			dc->setFont (kSystemFont, kSmall);
			dc->setFontColor (Theme::secondary);
			dc->drawString (cells[i].label, CRect (cell.left, cell.top + 6, cell.right, cell.top + 20), kCenterText);
			dc->setFont (mono, kBody, kBoldFace);
			dc->setFontColor (cells[i].color);
			dc->drawString (cells[i].value.c_str (), CRect (cell.left, cell.top + 22, cell.right, cell.top + 40),
			                kCenterText);
		}
		resetArea = CRect (card.left, card.top, card.right, card.bottom);    // a click resets peak and clips

		// FLLink's job: what Astra runs right now, or the last result
		CCoord y = y0 + 182;
		// Tim: FLLink works without mouse and keyboard -> a calm blue frame, no orange card, the window stays put
		bool working = (connectorUp && jobStarted > 0) || stepFromStatus;
		if (working && !busyActive (t))
		{
			CRect frame (x0 + kMargin - 6, y - 4, right + 6, y + 40);
			rounded (dc, frame, 8, CColor (10, 132, 255, 40));
		}
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (working ? Theme::blue : Theme::secondary);
		std::string jobHead = working && !busyActive (t) ? "FLLink is working  \xC2\xB7  you can keep using FL" : "Job";
		if (batchTotal > 1)                                        // jobs in a row (Tim): where in the batch we are
			jobHead += format ("  \xC2\xB7  task %d of %d", std::min (batchDone + 1, batchTotal), batchTotal);
		else if (queue > 0)
			jobHead += format ("  \xC2\xB7  %d waiting", queue);
		if (jobsDone > 0)
			jobHead += format ("  \xC2\xB7  %d done", jobsDone);
		dc->drawString (jobHead.c_str (), CRect (x0 + kMargin, y, right, y + 14), kLeftText);
		std::string jobLine;
		CColor jobColor = Theme::label;
		int jobShape = -1;
		if (connectorUp && !jobPurpose.empty ())
		{
			jobLine = jobPurpose + format ("  \xC2\xB7  %s", clock (t - jobStarted).c_str ());
			if (stepTotal > 1)
				jobLine += format ("  \xC2\xB7  step %d/%d", std::min (stepDone + 1, stepTotal), stepTotal);
			jobShape = 3;
			jobColor = Theme::blue;
		}
		else if (connectorUp && jobStarted > 0)
		{
			jobLine = format ("Running  \xC2\xB7  %s", clock (t - jobStarted).c_str ());
			jobShape = 3;
			jobColor = Theme::blue;
		}
		else if (stepFromStatus)                                    // an MCP call: no connector job, only its steps
		{
			jobLine = (stepPurpose.empty () ? std::string ("Script") : stepPurpose) +
			          format ("  \xC2\xB7  step %d/%d", std::min (stepDone + 1, stepTotal), stepTotal);
			jobShape = 3;
			jobColor = Theme::blue;
		}
		// A running job keeps its line. Before, a job without a step name fell through to the last result's line.
		if (jobShape == 3)
		{
			if (!stepName.empty () && stepTotal > 1)
				jobLine += "  \xC2\xB7  " + stepName;
		}
		else if (lastEnded > 0)
		{
			std::string what = lastPurpose.empty () ? std::string ("Script") : lastPurpose;
			jobLine = (lastOk ? std::string () : std::string ("Error: ")) + what + format ("  \xC2\xB7  %.1f s  \xC2\xB7  ", lastSeconds) + ago (t - lastEnded);
			jobShape = lastOk ? 4 : 5;
			jobColor = lastOk ? Theme::green : Theme::red;
		}
		else
			jobLine = "none yet";
		CCoord tx = x0 + kMargin;
		if (jobShape >= 0)
		{
			symbol (dc, jobShape, jobColor, CRect (tx, y + 20, tx + 12, y + 32));
			tx += 20;
		}
		dc->setFont (kSystemFont, kBody);
		dc->setFontColor (jobShape >= 0 ? Theme::label : Theme::secondary);
		fit (dc, jobLine, CRect (tx, y + 16, right, y + 36));

		// latest recording
		y = y0 + 230;
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		dc->drawString ("Last recording", CRect (x0 + kMargin, y, right, y + 14), kLeftText);
		std::string line1 = summary, line2 = file;
		if (line1.empty ())
		{
			long long frames = state->takeFrames.load ();
			double takeRate = state->takeRate.load ();
			line1 = frames > 0 && takeRate > 0 ? format ("%.1f s recorded", frames / takeRate) : "none yet";
		}
		dc->setFont (kSystemFont, kBody);
		dc->setFontColor (summary.empty () && line1 == "none yet" ? Theme::secondary : Theme::label);
		fit (dc, line1, CRect (x0 + kMargin, y + 16, right, y + 34));
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		fit (dc, line2, CRect (x0 + kMargin, y + 34, right, y + 48));

		// slot check: FLLink refuses to record when the tap is not in the last slot
		y = y0 + 292;
		if (slotKnown && !slotOk)
		{
			symbol (dc, 5, Theme::orange, CRect (x0 + kMargin, y + 2, x0 + kMargin + 12, y + 14));
			dc->setFont (kSystemFont, kBody);
			dc->setFontColor (Theme::orange);
			std::string where = slotWhere.empty () ? std::string ("this track") : slotWhere;
			std::string msg = slotVisual > 0 ? format ("Tap is in slot %d of %s, not the last", slotVisual,
			                                           where.c_str ())
			                                 : "Tap not in the last slot of " + where;
			fit (dc, msg, CRect (x0 + kMargin + 20, y - 2, right, y + 18));
		}
		else if (slotKnown)
		{
			symbol (dc, 4, Theme::green, CRect (x0 + kMargin, y + 2, x0 + kMargin + 12, y + 14));
			dc->setFont (kSystemFont, kBody);
			dc->setFontColor (Theme::secondary);
			std::string msg = "In the last slot" + (slotWhere.empty () ? std::string () : " of " + slotWhere);
			fit (dc, msg, CRect (x0 + kMargin + 20, y - 2, right, y + 18));
		}

		// hands off: while FLLink presses keys or records, a large warning covers the lower half
		errorCard = CRect ();
		doneCard = CRect ();
		confirmButton = CRect ();
		if (busyActive (t))
			drawBusy (dc, t);
		else if (doneShown (t))
		{
			drawDone (dc);
			setDirty (false);
			return;                                                // covers the connector row, like the error
		}
		else if (errorShown ())
		{
			drawError (dc);
			setDirty (false);
			return;                                                // the error covers the connector row
		}

		// connector row
		if (busyActive (t))
		{
			setDirty (false);
			return;                                                // the warning covers it
		}
		bool starting = !connectorUp && t - startedAt < 15.0;
		dc->setFillColor (Theme::separator);
		dc->drawRect (CRect (x0, y0 + kHeight - 50, x0 + kWidth, y0 + kHeight - 49), kDrawFilled);
		CCoord rowTop = y0 + kHeight - 39, rowBottom = rowTop + kButtonHeight;
		symbol (dc, connectorUp ? 0 : starting ? 3 : 2, connectorUp ? Theme::green : starting ? Theme::yellow : Theme::gray,
		        CRect (x0 + kMargin, rowTop + 8, x0 + kMargin + 12, rowTop + 20));
		std::string label = connectorUp ? "Connector running" : starting ? "Connector starting \xE2\x80\xA6"
		                                                                       : "Connector off";
		if (connectorUp && !connectorVersion.empty ())
			label += "  \xC2\xB7  " + connectorVersion;
		dc->setFont (kSystemFont, kBody);
		dc->setFontColor (connectorUp ? Theme::label : Theme::secondary);
		dc->drawString (label.c_str (), CRect (x0 + kMargin + 20, rowTop, right - 160, rowBottom), kLeftText);
		button = CRect ();
		if (!connectorUp && !starting)
		{
			if (launcherReady)
			{
				button = CRect (right - 150, rowTop, right, rowBottom);
				rounded (dc, button, 6, hover ? CColor (40, 160, 255) : Theme::blue);
				dc->setFont (kSystemFont, kBody, kBoldFace);
				dc->setFontColor (Theme::label);
				dc->drawString ("Start connector", button, kCenterText);
			}
			else
			{
				dc->setFont (kSystemFont, kBody);
				dc->setFontColor (Theme::secondary);
				dc->drawString ("Run fllink install", CRect (right - 200, rowTop, right, rowBottom),
				                kRightText);
			}
		}
		setDirty (false);
	}

	void onMouseDownEvent (MouseDownEvent& event) override
	{
		if (!event.buttonState.isLeft ())
			return;
		if (!button.isEmpty () && button.pointInside (event.mousePosition))
		{
			if (startConnector ())
				startedAt = now ();
			invalid ();
			event.consumed = true;
		}
		else if (!confirmButton.isEmpty () && confirmButton.pointInside (event.mousePosition))
		{
			// The user says the step is done (FLLink cannot see it itself, e.g. a choice inside a plug-in window).
			// FLLink reads tap/confirm.txt; it holds the card's start time, so an old click never counts.
			std::error_code ec;
			std::filesystem::path file = fllinkDir () / "tap" / "confirm.txt";
			std::filesystem::create_directories (file.parent_path (), ec);
			std::ofstream f (file, std::ios::binary | std::ios::trunc);
			f << std::fixed << busySince;
			confirmedSince = busySince;
			invalid ();
			event.consumed = true;
		}
		else if (!doneCard.isEmpty () && doneCard.pointInside (event.mousePosition))
		{
			doneDismissed = finishedEnded;
			invalid ();
			event.consumed = true;
		}
		else if (!errorCard.isEmpty () && errorCard.pointInside (event.mousePosition))
		{
			errorDismissed = lastEnded;
			invalid ();
			event.consumed = true;
		}
		else if (resetArea.pointInside (event.mousePosition))
		{
			state->clips = 0;
			maxPeak = -120.0;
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

	void onMouseWheelEvent (MouseWheelEvent& event) override
	{
		if (errorCard.isEmpty () || !errorCard.pointInside (event.mousePosition))
			return;
		errorScroll = std::max (0, errorScroll + (event.deltaY < 0 ? 3 : -3));
		invalid ();
		event.consumed = true;
	}

private:
	// All tasks of a batch are through (Tim): a large green card until the user clicks it or new work starts.
	bool doneShown (double t) const
	{
		return finishedEnded > 0 && !sameTime (finishedEnded, doneDismissed) && t - finishedEnded < kDoneSeconds &&
		       !(connectorUp && (jobStarted > 0 || batchTotal > 0));
	}

	void drawDone (CDrawContext* dc)
	{
		CRect card (x0 + kMargin, y0 + 178, x0 + kWidth - kMargin, y0 + kHeight - kMargin);
		doneCard = card;
		const CColor fill = finishedFailed ? Theme::orange : Theme::green, ink (0, 0, 0);
		rounded (dc, card, 10, fill);
		CCoord left = card.left + 16, right = card.right - 16, y = card.top + 14;
		symbol (dc, finishedFailed ? 5 : 4, ink, CRect (left, y, left + 28, y + 28));
		dc->setFont (kSystemFont, 22, kBoldFace);
		dc->setFontColor (ink);
		dc->drawString ("Done", CRect (left + 40, y - 2, right, y + 28), kLeftText);
		dc->setFont (kSystemFont, 15, kBoldFace);
		std::string what = finishedTasks == 1 ? "1 task" : format ("%d tasks", finishedTasks);
		what += " in " + clock (finishedSeconds + 0.5);
		if (finishedFailed)
			what += format ("  \xC2\xB7  %d failed", finishedFailed);
		dc->drawString (what.c_str (), CRect (left, y + 36, right, y + 56), kLeftText);
		dc->setFont (kSystemFont, kBody);
		dc->drawString (finishedFailed ? "FL is yours again. Click to see the last error." : "FL is yours again.",
		                CRect (left, y + 62, right, y + 78), kLeftText);
		dc->setFont (kSystemFont, kSmall);
		dc->drawString ("click to close", CRect (left, card.bottom - 24, right, card.bottom - 8), kRightText);
	}

	bool errorShown () const
	{
		return !lastOk && !lastError.empty () && lastEnded > 0 && !sameTime (lastEnded, errorDismissed) && !(connectorUp && jobStarted > 0);
	}

	// Breaks text into lines that fit `width`: at spaces, inside long words if needed, never inside a UTF-8 character.
	static std::vector<std::string> wrap (CDrawContext* dc, const std::string& text, CCoord width)
	{
		std::vector<std::string> lines;
		size_t start = 0;
		while (start <= text.size ())
		{
			size_t end = text.find ('\n', start);
			std::string para = text.substr (start, end == std::string::npos ? std::string::npos : end - start);
			std::string line;
			size_t i = 0;
			while (i < para.size ())
			{
				size_t n = 1;
				while (i + n < para.size () && ((unsigned char)para[i + n] & 0xC0) == 0x80)
					++n;
				std::string ch = para.substr (i, n);
				if (dc->getStringWidth ((line + ch).c_str ()) > width && !line.empty ())
				{
					size_t space = line.rfind (' ');
					if (ch != " " && space != std::string::npos && space > 0)
					{
						lines.push_back (line.substr (0, space));
						line = line.substr (space + 1);
					}
					else
					{
						lines.push_back (line);
						line.clear ();
					}
					if (ch == " ")
					{
						i += n;
						continue;
					}
				}
				line += ch;
				i += n;
			}
			lines.push_back (line);
			if (end == std::string::npos)
				break;
			start = end + 1;
		}
		while (!lines.empty () && lines.back ().empty ())
			lines.pop_back ();
		return lines;
	}

	// Red card with the failed job's WHOLE answer, wrapped; the wheel scrolls, a click closes it until the next error.
	void drawError (CDrawContext* dc)
	{
		CRect card (x0 + kMargin, y0 + 178, x0 + kWidth - kMargin, y0 + kHeight - kMargin);
		errorCard = card;
		rounded (dc, card, 10, CColor (70, 22, 24));
		CCoord left = card.left + 14, right = card.right - 14, y = card.top + 10;
		dc->setFont (kSystemFont, 15, kBoldFace);
		dc->setFontColor (Theme::red);
		std::string head = "Error: " + (lastPurpose.empty () ? std::string ("script") : lastPurpose);
		fit (dc, head, CRect (left, y, right - 70, y + 20));
		dc->setFont (kSystemFont, kSmall);
		dc->setFontColor (Theme::secondary);
		dc->drawString ("click to close", CRect (right - 70, y + 2, right, y + 18), kRightText);
		dc->setFont (mono, kSmall);
		dc->setFontColor (Theme::label);
		auto lines = wrap (dc, lastError, right - left);
		const CCoord lineHeight = 14;
		CCoord top = y + 26, bottom = card.bottom - 10;
		int fits = std::max (1, (int)((bottom - top) / lineHeight));
		if ((int)lines.size () > fits)
			fits = std::max (1, fits - 1);                         // the last row says where you are
		int maxScroll = std::max (0, (int)lines.size () - fits);
		errorScroll = std::min (errorScroll, maxScroll);
		for (int k = 0; k < fits && errorScroll + k < (int)lines.size (); ++k)
			dc->drawString (lines[errorScroll + k].c_str (),
			                CRect (left, top + k * lineHeight, right, top + (k + 1) * lineHeight), kLeftText);
		if (maxScroll > 0)
		{
			dc->setFont (kSystemFont, kSmall);
			dc->setFontColor (Theme::secondary);
			std::string more = format ("lines %d-%d of %d, scroll for more", errorScroll + 1,
			                           std::min ((int)lines.size (), errorScroll + fits), (int)lines.size ());
			dc->drawString (more.c_str (), CRect (left, bottom - lineHeight, right, bottom), kRightText);
		}
	}

	bool busyActive (double t) const
	{
		if (busySince <= 0)
			return false;
		if (busyHeld)
			return true;
		if (busyUntil > 0)
			return t < busyUntil + 5.0;                            // a few seconds of grace for the last steps
		return t - busySince < kBusyLimit;                         // no known end: never longer than this
	}

	// Orange card with dark text (contrast 9:1), a warning shape and words, the reason and the time left.
	void drawBusy (CDrawContext* dc, double t)
	{
		CRect card (x0 + kMargin, y0 + 178, x0 + kWidth - kMargin, y0 + kHeight - kMargin);
		const CColor fill = busyAsk ? Theme::blue : Theme::orange;
		rounded (dc, card, 10, fill);
		const CColor ink = busyAsk ? CColor (255, 255, 255) : CColor (0, 0, 0);
		CCoord left = card.left + 16, right = card.right - 16, y = card.top + 14;
		dc->setFillColor (ink);
		dc->drawPolygon ({CPoint (left + 14, y), CPoint (left + 28, y + 26), CPoint (left, y + 26)}, kDrawFilled);
		dc->setFillColor (fill);
		dc->drawRect (CRect (left + 12.5, y + 8, left + 15.5, y + 18), kDrawFilled);
		dc->drawRect (CRect (left + 12.5, y + 20, left + 15.5, y + 23), kDrawFilled);
		dc->setFont (kSystemFont, 22, kBoldFace);
		dc->setFontColor (ink);
		dc->drawString (busyAsk ? "Your turn in FL" : "FLLink is working", CRect (left + 40, y - 2, right, y + 28), kLeftText);
		dc->setFont (kSystemFont, 15, kBoldFace);
		dc->drawString (busyAsk ? "FLLink is waiting for this step" :
		                busyKeys ? "Do not use mouse and keyboard" : "Please do not use FL",
		                CRect (left, y + 36, right, y + 56), kLeftText);
		dc->setFont (kSystemFont, kBody);
		CCoord barTop = card.bottom - 40;
		auto reason = wrap (dc, busyReason, right - left);         // the whole text, as many lines as fit
		for (size_t k = 0; k < reason.size () && y + 62 + (k + 1) * 16 <= barTop; ++k)
			dc->drawString (reason[k].c_str (), CRect (left, y + 62 + k * 16, right, y + 62 + (k + 1) * 16), kLeftText);
		std::string left_;
		bool steps = (stepFromStatus || (connectorUp && jobStarted > 0)) && stepTotal > 1 && stepDone < stepTotal;
		if (steps && !busyAsk)
		{
			// the script's own steps (Tim): "Step 2 of 14" and the name of the step, one bar for the whole script
			double done = std::min ((double)stepTotal, (double)stepDone);
			left_ = format ("Step %d of %d", stepDone + 1, stepTotal);
			if (!stepName.empty ())
				left_ += "  \xC2\xB7  " + stepName;
			if (batchTotal > 1)
				left_ += format ("  \xC2\xB7  task %d of %d", std::min (batchDone + 1, batchTotal), batchTotal);
			CRect track (left, barTop + 24, right, barTop + 30);
			rounded (dc, track, 3, CColor (0, 0, 0, 60));
			CRect bar = track;
			bar.right = track.left + track.getWidth () * (batchTotal > 1 ?
			            (batchDone + done / stepTotal) / batchTotal : done / stepTotal);
			if (bar.right > bar.left + 1)
				rounded (dc, bar, 3, ink);
		}
		else if (batchTotal > 1)
		{
			// several tasks in a row (Tim): one bar over all of them, not a countdown per step
			double step = busyUntil > 0 && !busyHeld ?
			              std::clamp (1.0 - (busyUntil - t) / std::max (0.1, busyUntil - busySince), 0.0, 0.95) : 0.0;
			double done = std::min ((double)batchTotal, batchDone + step);
			left_ = format ("Task %d of %d", std::min (batchDone + 1, batchTotal), batchTotal);
			if (done > 0.2)
			{
				double rest = (t - batchSince) / done * (batchTotal - done);
				left_ += "  \xC2\xB7  about " + clock (rest + 0.999) + " left";
			}
			CRect track (left, barTop + 24, right, barTop + 30);
			rounded (dc, track, 3, CColor (0, 0, 0, 60));
			CRect bar = track;
			bar.right = track.left + track.getWidth () * done / batchTotal;
			if (bar.right > bar.left + 1)
				rounded (dc, bar, 3, ink);
		}
		else if (busyUntil > 0)
		{
			double rest = std::max (0.0, busyUntil - t), total = std::max (0.1, busyUntil - busySince);
			left_ = rest > 0 ? clock (rest + 0.999) + " left" : "almost done";
			CRect track (left, barTop + 24, right, barTop + 30);
			rounded (dc, track, 3, CColor (0, 0, 0, 60));
			CRect done = track;
			done.right = track.left + track.getWidth () * std::clamp (1.0 - rest / total, 0.0, 1.0);
			if (done.right > done.left + 1)
				rounded (dc, done, 3, ink);
		}
		else
			left_ = "for " + clock (t - busySince);
		dc->setFont (mono, 17, kBoldFace);
		dc->setFontColor (ink);
		dc->drawString (left_.c_str (), CRect (left, barTop, right, barTop + 22), kLeftText);
		if (busyAsk && !busyConfirm.empty ())
		{
			// a white button on the blue card: the user clicks it when the step is done
			bool sent = sameTime (confirmedSince, busySince);
			CRect b (right - 150, barTop - 6, right, barTop + 22);
			rounded (dc, b, 8, sent ? CColor (255, 255, 255, 120) : CColor (255, 255, 255));
			dc->setFont (kSystemFont, 15, kBoldFace);
			dc->setFontColor (Theme::blue);
			dc->drawString (sent ? "Checking..." : busyConfirm.c_str (), b, kCenterText);
			confirmButton = b;
		}
	}

	static std::string join (const std::vector<std::string>& parts)
	{
		std::string s;
		for (auto& p : parts)
			s += (s.empty () ? "" : "   \xC2\xB7   ") + p;
		return s;
	}

	static void rounded (CDrawContext* dc, const CRect& r, CCoord radius, const CColor& color)
	{
		dc->setFillColor (color);
		if (auto path = owned (dc->createRoundRectGraphicsPath (r, std::min (radius, r.getHeight () / 2))))
			dc->drawGraphicsPath (path, CDrawContext::kPathFilled);
		else
			dc->drawRect (r, kDrawFilled);
	}

	// Shapes that carry the meaning together with the color:
	// 0 filled circle (on), 1 square (recording), 2 ring (off), 3 triangle right (running), 4 check (ok), 5 warning
	static void symbol (CDrawContext* dc, int shape, const CColor& color, const CRect& r)
	{
		dc->setFillColor (color);
		dc->setFrameColor (color);
		dc->setLineWidth (2);
		CRect in = r;
		switch (shape)
		{
			case 0: dc->drawEllipse (r, kDrawFilled); break;
			case 1: in.inset (1, 1); dc->drawRect (in, kDrawFilled); break;
			case 2: in.inset (1, 1); dc->drawEllipse (in, kDrawStroked); break;
			case 3:
				dc->drawPolygon ({CPoint (r.left + 1, r.top), CPoint (r.right, r.top + r.getHeight () / 2),
				                  CPoint (r.left + 1, r.bottom)}, kDrawFilled);
				break;
			case 4:
				dc->drawEllipse (r, kDrawFilled);
				dc->setFrameColor (Theme::background);
				dc->drawLines ({{CPoint (r.left + 3, r.top + 6), CPoint (r.left + 5, r.top + 9)},
				                {CPoint (r.left + 5, r.top + 9), CPoint (r.left + 9.5, r.top + 3)}});
				break;
			case 5:
				dc->drawPolygon ({CPoint (r.left + r.getWidth () / 2, r.top), CPoint (r.right, r.bottom),
				                  CPoint (r.left, r.bottom)}, kDrawFilled);
				dc->setFillColor (Theme::background);
				dc->drawRect (CRect (r.left + 5.25, r.top + 4, r.left + 6.75, r.top + 8.5), kDrawFilled);
				dc->drawRect (CRect (r.left + 5.25, r.top + 9.5, r.left + 6.75, r.top + 11), kDrawFilled);
				break;
		}
	}

	// Draws text cut to the rectangle with an ellipsis, never through the middle of a UTF-8 character.
	static void fit (CDrawContext* dc, std::string text, const CRect& r)
	{
		if (dc->getStringWidth (text.c_str ()) > r.getWidth ())
		{
			const std::string dots = "\xE2\x80\xA6";
			while (!text.empty () && dc->getStringWidth ((text + dots).c_str ()) > r.getWidth ())
			{
				text.pop_back ();
				while (!text.empty () && ((unsigned char)text.back () & 0xC0) == 0x80)
					text.pop_back ();
				if (!text.empty () && ((unsigned char)text.back () & 0xC0) == 0xC0)
					text.pop_back ();
			}
			text += dots;
		}
		dc->drawString (text.c_str (), r, kLeftText);
	}

	void readStatus ()
	{
		double t = now ();
		std::string beat = readFile (connectorFile ());
		double connectorBeat = number (beat, "time", 0.0);
		connectorUp = t - connectorBeat < kConnectorSeconds;
		connectorVersion = field (beat, "version");
		queue = (int)number (beat, "queue", 0.0);
		jobsDone = (int)number (beat, "done", 0.0);
		std::string job = field (beat, "job");
		jobPurpose = field (job, "purpose");
		jobStarted = number (job, "started", 0.0);
		std::string step = field (job, "step");                // the script's top-level steps (Tim: "2/14")
		stepDone = (int)number (step, "done", 0.0);
		stepTotal = (int)number (step, "total", 0.0);
		stepName = field (step, "name");
		std::string last = field (beat, "last");
		lastPurpose = field (last, "purpose");
		lastOk = field (last, "ok") == "true";
		std::string err = field (last, "error");
		if (err != lastError)
			errorScroll = 0;                                       // a new error starts at its first line
		lastError = err;
		lastSeconds = number (last, "seconds", 0.0);
		lastEnded = number (last, "ended", 0.0);
		std::string fin = field (beat, "finished");
		finishedEnded = number (fin, "ended", 0.0);
		finishedTasks = (int)number (fin, "done", 0.0);
		finishedFailed = (int)number (fin, "failed", 0.0);
		finishedSeconds = number (fin, "seconds", 0.0);
		std::string batch = field (beat, "batch");
		batchDone = (int)number (batch, "done", 0.0);
		batchTotal = (int)number (batch, "total", 0.0);
		batchSince = number (batch, "since", 0.0);
		std::error_code ec;
		launcherReady = std::filesystem::exists (launcherFile (), ec);

		std::string json = readFile (statusFile ());
		if (json.empty ())
			return;
		heartbeat = number (json, "time", 0.0);
		std::string busy = field (json, "busy");
		busySince = number (busy, "since", 0.0);
		busyUntil = number (busy, "until", 0.0);
		busyKeys = field (busy, "keys") == "true";
		stepFromStatus = false;
		if (stepTotal == 0)                                        // MCP runs scripts without the connector
		{
			std::string st = field (json, "step");
			if (!st.empty () && st != "null")
			{
				stepDone = (int)number (st, "done", 0.0);
				stepTotal = (int)number (st, "total", 0.0);
				stepName = field (st, "name");
				stepPurpose = field (st, "purpose");
				stepFromStatus = stepTotal > 0 && stepDone < stepTotal;
			}
		}
		busyReason = field (busy, "reason");
		busyAsk = field (busy, "ask") == "true";
		busyConfirm = field (busy, "confirm");
		busyHeld = false;
		if (!busy.empty () && batchSince > 0)
			busyBatch = batchSince;
		else if (busy.empty () && batchSince > 0 && sameTime (busyBatch, batchSince) && connectorUp && batchTotal > 1 &&
		         (!jobPurpose.empty () || queue > 0))
		{
			busyHeld = true;                                       // the next task of the batch comes in a moment:
			busySince = batchSince;                                // no flicker, the bar keeps counting all tasks
			busyReason = jobPurpose.empty () ? "Starting the next task" : jobPurpose;
		}
		std::string slot = field (json, "slot");
		slotKnown = !slot.empty ();
		slotOk = field (slot, "ok") == "true";
		slotVisual = (int)number (slot, "visual", 0.0);
		slotWhere = field (slot, "where");
		std::string part = field (json, "last");
		if (part.empty ())
			return;
		std::string where = field (part, "where"), seconds = field (part, "seconds");
		std::string lufs = field (part, "lufs"), peak = field (part, "true_peak_db");
		std::string s = where;
		auto add = [&] (const std::string& v, const char* unit) {
			if (v.empty ())
				return;
			if (!s.empty ())
				s += "  \xC2\xB7  ";
			s += v + unit;
		};
		add (seconds, " s");
		add (lufs, " LUFS");
		add (peak, " dBTP");
		summary = s;
		file = field (part, "file");
	}

	TapState* state;
	SharedPointer<CFontDesc> mono, monoSmall;
	CCoord x0 = 0, y0 = 0;
	double level[2] {-120, -120}, hold[2] {-120, -120}, holdTime[2] {0, 0}, maxPeak = -120.0, correlation = 2.0;
	double heartbeat = 0, lastRead = 0, startedAt = 0;
	bool launcherReady = false, hover = false, connectorUp = false;
	std::string connectorVersion;
	int queue = 0, jobsDone = 0;
	std::string jobPurpose, lastPurpose;
	double jobStarted = 0, lastSeconds = 0, lastEnded = 0;
	bool lastOk = false;
	std::string lastError;                     // the failed job's whole answer, shown in the red card
	double errorDismissed = 0;                 // lastEnded of the error the user closed
	int errorScroll = 0;                       // first line shown
	CRect errorCard, doneCard, confirmButton;
	std::string busyConfirm;                   // label of the "I did it" button on the blue card, "" for none
	double confirmedSince = 0;                 // the card (busySince) the user clicked it for
	double finishedEnded = 0, finishedSeconds = 0, doneDismissed = 0;   // connector.json "finished": the "Done" card
	int finishedTasks = 0, finishedFailed = 0;
	bool slotKnown = false, slotOk = false;
	int slotVisual = 0;
	std::string slotWhere;
	double busySince = 0, busyUntil = 0;
	bool busyKeys = false, busyAsk = false;    // busyAsk: FLLink waits for the user (blue card, "Your turn in FL")
	std::string busyReason;
	int stepDone = 0, stepTotal = 0;
	bool stepFromStatus = false;
	std::string stepPurpose;                   // the MCP call's purpose (status.json "step")               // the steps came from status.json (an MCP call), not the connector           // steps inside the running script (connector.json job "step")
	std::string stepName;
	int batchDone = 0, batchTotal = 0;         // jobs that came in a row (connector.json "batch"): one bar for all
	double batchSince = 0, busyBatch = 0;      // busyBatch: the batch in which a warning was shown
	bool busyHeld = false;                     // between two jobs of that batch the warning stays up
	CRect button, resetArea;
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
