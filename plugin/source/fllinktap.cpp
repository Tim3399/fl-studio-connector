// FLLink Tap: a pass-through VST3 effect that records the signal of the mixer track it sits on.
//
// FL's script API has no audio, so FLLink puts this plug-in on the master (and on single tracks for
// stems) and arms it through its parameters. It needs no operating-system permission and no audio
// driver, and works the same on macOS and Windows.
//
// Parameters (set by the FL controller script with plugins.setParamValue):
//   0 Record  0/1     arm or stop. Takes effect at the sample offset FL gives.
//   1 Take    0..9999 normalized value * 9999, part of the file name
//   2 Track   0..999  normalized value * 999, part of the file name
//   3 Project read-only; its display text is an id the plug-in keeps in the project file. FLLink names the
//             project's change log after it, so the log follows the project, whatever its file is called.
//   4 Offline 0/1     arm for FL's own export: the next OFFLINE render (File > Export, the host's processMode is
//             kOffline) is recorded from its first to its last block, as fast as FL renders, then the arm is used
//             up. Real-time playback is never recorded through this switch. The .json then says "offline": true.
//
// While armed, a writer thread stores in <home>/FLLink/tap:
//   take<T>-track<N>.f32   interleaved float32 stereo
//   take<T>-track<N>.idx   one record per audio block: int64 projectTimeSamples, int32 frames, int32 flags
//   take<T>-track<N>.ppq   one float64 per audio block: song position in quarter notes, -1 if the host gives none
//   take<T>-track<N>.json  {"rate", "frames", "overflow", "done"}; done turns true once all is on disk
// The audio thread never allocates, locks or touches files.
//
// The window (tapeditor.cpp) shows status, transport, L/R meters, loudness, FLLink's current job and the latest
// recording.
//
// FLLink Stems (prototype) is the same plug-in with kStemBuses extra stereo inputs (aux buses). In FL the mixer tracks
// routed or sidechained into the track it sits on can be mapped to these inputs (wrapper: Processing > Auto map
// inputs). It then records the main input plus every aux input in ONE file of 2 * (1 + kStemBuses) channels, so a
// whole song's stems come from one playback. The .json says "channels".
#include "tapeditor.h"

#include "base/source/fstreamer.h"
#include "pluginterfaces/base/ibstream.h"
#include "pluginterfaces/base/ustring.h"
#include "pluginterfaces/vst/ivstparameterchanges.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"
#include "public.sdk/source/main/pluginfactory.h"
#include "public.sdk/source/vst/vstsinglecomponenteffect.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <random>
#include <string>
#include <thread>
#include <vector>

namespace FLLink {
using namespace Steinberg;
using namespace Steinberg::Vst;

static constexpr int kVersion = 4;
static constexpr int32 kStemBuses = 16;
enum ParamIds : ParamID { kRecord = 0, kTake = 1, kTrack = 2, kProject = 3, kOfflineArm = 4, kNumParams };
// Not kOffline: that is the SDK's process mode (2). A parameter of that name hid it here, so the render was never seen.
static_assert (kOffline == Steinberg::Vst::ProcessModes::kOffline, "kOffline is the host's process mode");

// Shows a fixed text instead of a number: the project id.
class TextParam : public Parameter
{
public:
	TextParam (const TChar* title, ParamID tag, const std::string* text)
	: Parameter (title, tag, nullptr, 0, 0, ParameterInfo::kIsReadOnly), text (text) {}
	void toString (ParamValue, String128 string) const SMTG_OVERRIDE
	{
		size_t i = 0;
		for (; i < text->size () && i < 127; ++i)
			string[i] = (char16)(*text)[i];
		string[i] = 0;
	}

private:
	const std::string* text;
};

static std::string newId ()
{
	std::random_device rd;
	char buf[17];
	std::snprintf (buf, sizeof buf, "%08x%08x", rd (), rd ());
	return buf;
}
static const FUID kTapUID (0x4F4C4C4B, 0x54617031, 0x8A4C1B2E, 0x5D0E7A11);
static const FUID kStemsUID (0x4F4C4C4B, 0x5374656D, 0x8A4C1B2E, 0x5D0E7A12);

// Single producer (audio thread), single consumer (writer thread).
template <typename T>
class Ring
{
public:
	void allocate (size_t capacity) { buf.assign (capacity, T{}); head = tail = 0; }
	size_t free () const { return buf.size () - (head.load (std::memory_order_relaxed) - tail.load (std::memory_order_acquire)); }
	size_t used () const { return head.load (std::memory_order_acquire) - tail.load (std::memory_order_relaxed); }
	bool push (const T* src, size_t n)
	{
		if (buf.empty () || n > free ())
			return false;
		size_t h = head.load (std::memory_order_relaxed);
		for (size_t i = 0; i < n; ++i)
			buf[(h + i) % buf.size ()] = src[i];
		head.store (h + n, std::memory_order_release);
		return true;
	}
	size_t pop (T* dst, size_t n)
	{
		n = std::min (n, used ());
		size_t t = tail.load (std::memory_order_relaxed);
		for (size_t i = 0; i < n; ++i)
			dst[i] = buf[(t + i) % buf.size ()];
		tail.store (t + n, std::memory_order_release);
		return n;
	}

private:
	std::vector<T> buf;
	std::atomic<size_t> head {0}, tail {0};
};

struct Event
{
	enum Kind : int32 { Start, Block, Stop } kind;
	int32 frames;     // Block; Start and Stop: 1 = offline render
	int32 flags;      // Block: 1 = transport playing
	int32 take, track;
	int32 channels;   // interleaved channels per frame
	int64 projectTime;
	double rate;
	double ppq;       // Block: song position in quarter notes, -1 unknown
};

class Tap : public SingleComponentEffect
{
public:
	static FUnknown* create (void*) { return static_cast<IAudioProcessor*> (new Tap); }
	static FUnknown* createStems (void*)
	{
		auto* t = new Tap;
		t->aux = kStemBuses;
		return static_cast<IAudioProcessor*> (t);
	}

	tresult PLUGIN_API initialize (FUnknown* context) SMTG_OVERRIDE
	{
		tresult r = SingleComponentEffect::initialize (context);
		if (r != kResultOk)
			return r;
		addAudioInput (STR16 ("Input"), SpeakerArr::kStereo);
		addAudioOutput (STR16 ("Output"), SpeakerArr::kStereo);
		for (int32 b = 1; b <= aux; ++b)
		{
			char ascii[32];
			std::snprintf (ascii, sizeof ascii, "Track %d", (int)b);
			Steinberg::UString128 label;
			label.fromAscii (ascii);
			addAudioInput (label, SpeakerArr::kStereo, kAux, BusInfo::kDefaultActive);
		}
		parameters.addParameter (STR16 ("Record"), nullptr, 1, 0, ParameterInfo::kCanAutomate, kRecord);
		parameters.addParameter (STR16 ("Take"), nullptr, 9999, 0, ParameterInfo::kCanAutomate, kTake);
		parameters.addParameter (STR16 ("Track"), nullptr, 999, 0, ParameterInfo::kCanAutomate, kTrack);
		projectId = newId ();                // replaced by setState when the project already has one
		parameters.addParameter (new TextParam (STR16 ("Project"), kProject, &projectId));
		parameters.addParameter (STR16 ("Offline"), nullptr, 1, 0, ParameterInfo::kCanAutomate, kOfflineArm);
		audio.allocate (aux ? (1 << 24) : (1 << 21));   // ~21 s (Tap) or ~10 s (Stems) at 48 kHz before the writer must catch up
		events.allocate (1 << 14);
		running = true;
		writer = std::thread ([this] { writeLoop (); });
		// Tim: starting the connector is never the user's task. While FL runs with a tap, a missing connector is
		// started (first check after FL had 15 s to settle, then every 10 s).
		keeper = std::thread ([this] {
			for (int k = 0; running; ++k)
			{
				std::this_thread::sleep_for (std::chrono::milliseconds (250));
				if (k % 8 == 0)
					markAlive (this);
				if (k >= 60 && k % 40 == 0)
					keepConnectorRunning ();
			}
		});
		return kResultOk;
	}

	tresult PLUGIN_API terminate () SMTG_OVERRIDE
	{
		running = false;
		if (writer.joinable ())
			writer.join ();
		if (keeper.joinable ())
			keeper.join ();
		markGone (this);
		return SingleComponentEffect::terminate ();
	}

	IPlugView* PLUGIN_API createView (FIDString name) SMTG_OVERRIDE
	{
		if (name && std::string (name) == ViewType::kEditor)
			return createEditor (this, &ui);
		return nullptr;
	}

	tresult PLUGIN_API setBusArrangements (SpeakerArrangement* inputs, int32 numIns, SpeakerArrangement* outputs,
	                                       int32 numOuts) SMTG_OVERRIDE
	{
		if (numIns != 1 + aux || numOuts != 1 || outputs[0] != SpeakerArr::kStereo)
			return kResultFalse;
		for (int32 i = 0; i < numIns; ++i)
			if (inputs[i] != SpeakerArr::kStereo)
				return kResultFalse;
		return SingleComponentEffect::setBusArrangements (inputs, numIns, outputs, numOuts);
	}

	tresult PLUGIN_API canProcessSampleSize (int32 size) SMTG_OVERRIDE
	{
		return size == kSample32 ? kResultTrue : kResultFalse;
	}

	uint32 PLUGIN_API getProcessContextRequirements () SMTG_OVERRIDE
	{
		return IProcessContextRequirements::kNeedProjectTimeMusic | IProcessContextRequirements::kNeedTransportState |
		       IProcessContextRequirements::kNeedTempo | IProcessContextRequirements::kNeedTimeSignature |
		       IProcessContextRequirements::kNeedBarPositionMusic;
	}

	tresult PLUGIN_API setupProcessing (ProcessSetup& setup) SMTG_OVERRIDE
	{
		rate = setup.sampleRate;
		setupMode = setup.processMode;
		ui.setup (setup.sampleRate, setup.maxSamplesPerBlock);
		return SingleComponentEffect::setupProcessing (setup);
	}

	tresult PLUGIN_API setActive (TBool state) SMTG_OVERRIDE
	{
		if (!state && recording)            // also the end of an offline render
			stop ();
		return SingleComponentEffect::setActive (state);
	}

	tresult PLUGIN_API process (ProcessData& data) SMTG_OVERRIDE
	{
		int32 switchAt = -1;
		bool wantRecord = recording;
		if (auto* changes = data.inputParameterChanges)
		{
			for (int32 i = 0; i < changes->getParameterCount (); ++i)
			{
				auto* q = changes->getParameterData (i);
				int32 n = q ? q->getPointCount () : 0;
				ParamValue v;
				int32 offset;
				if (n == 0 || q->getPoint (n - 1, offset, v) != kResultOk)
					continue;
				ui.contact.store (std::chrono::duration<double> (
				    std::chrono::system_clock::now ().time_since_epoch ()).count ());
				switch (q->getParameterId ())
				{
					case kRecord:
						wantRecord = v > 0.5;
						switchAt = std::clamp (offset, 0, std::max (0, data.numSamples));
						break;
					case kTake: take = (int32)std::lround (v * 9999); break;
					case kTrack: track = (int32)std::lround (v * 999); break;
					case kOfflineArm: offlineArmed = v > 0.5; break;
				}
			}
		}
		if (data.numSamples <= 0 || data.numInputs < 1 || data.numOutputs < 1)
			return kResultOk;

		float** in = data.inputs[0].channelBuffers32;
		float** out = data.outputs[0].channelBuffers32;
		int32 inCh = data.inputs[0].numChannels, outCh = data.outputs[0].numChannels;
		for (int32 c = 0; c < outCh; ++c)
		{
			if (c < inCh && in[c] != out[c])
				std::copy (in[c], in[c] + data.numSamples, out[c]);
			else if (c >= inCh)
				std::fill (out[c], out[c] + data.numSamples, 0.f);
		}
		data.outputs[0].silenceFlags = data.inputs[0].silenceFlags;
		ui.meter (in, inCh, data.numSamples);

		int64 projectTime = -1;
		int32 flags = 0;
		double songQuarters = -1.0;
		if (auto* ctx = data.processContext)
		{
			if (ctx->state & ProcessContext::kPlaying)
				flags |= 1;
			projectTime = ctx->projectTimeSamples;
			ui.playing.store ((ctx->state & ProcessContext::kPlaying) != 0, std::memory_order_relaxed);
			ui.tempo.store (ctx->state & ProcessContext::kTempoValid ? ctx->tempo : 0.0, std::memory_order_relaxed);
			if (ctx->state & ProcessContext::kProjectTimeMusicValid)
				songQuarters = ctx->projectTimeMusic;
			ui.ppq.store (songQuarters, std::memory_order_relaxed);
			ui.barStart.store (ctx->state & ProcessContext::kBarPositionValid ? ctx->barPositionMusic : -1.0,
			                   std::memory_order_relaxed);
			bool sig = (ctx->state & ProcessContext::kTimeSigValid) != 0;
			ui.sigNum.store (sig ? ctx->timeSigNumerator : 0, std::memory_order_relaxed);
			ui.sigDen.store (sig ? ctx->timeSigDenominator : 0, std::memory_order_relaxed);
		}

		// FL's own export: armed, and the host renders offline. Recording ends when it goes back to real time.
		// Hosts say so in ProcessData, in ProcessSetup or in both.
		bool offline = data.processMode == kOffline || setupMode == kOffline;
		if (offlineArmed && offline && !recording)
		{
			wantRecord = true;
			switchAt = 0;
			offlineTake = true;
		}
		else if (recording && offlineTake && !offline)
		{
			stop ();
			return kResultOk;
		}

		int32 from = 0, to = data.numSamples;
		if (wantRecord != recording)
		{
			if (wantRecord)
			{
				from = switchAt < 0 ? 0 : switchAt;
				start (projectTime < 0 ? -1 : projectTime + from);
			}
			else
			{
				to = switchAt < 0 ? 0 : switchAt;
				write (data, 0, to, projectTime, flags, songQuarters);
				stop ();
				return kResultOk;
			}
		}
		if (recording)
		{
			write (data, from, to, projectTime < 0 ? -1 : projectTime + from, flags, songQuarters);
			ui.recFrames.fetch_add (std::max (0, to - from), std::memory_order_relaxed);
		}
		return kResultOk;
	}

	tresult PLUGIN_API setState (IBStream* state) SMTG_OVERRIDE
	{
		IBStreamer s (state, kLittleEndian);
		int32 version = 0, tk = 0;
		if (s.readInt32 (version) && s.readInt32 (tk))
		{
			track = tk;
			setParamNormalized (kTrack, tk / 999.0);
		}
		char id[17] = {};
		if (version >= 2 && s.readRaw (id, 16) == 16)
			projectId.assign (id, 16);
		int32 armed = 0, tk2 = 0;
		if (version >= 4 && s.readInt32 (armed) && s.readInt32 (tk2))   // FL may reload plug-ins for an export
		{
			offlineArmed = armed != 0;
			take = tk2;
			setParamNormalized (kOfflineArm, armed ? 1 : 0);
			setParamNormalized (kTake, tk2 / 9999.0);
		}
		return kResultOk;
	}

	tresult PLUGIN_API getState (IBStream* state) SMTG_OVERRIDE
	{
		IBStreamer s (state, kLittleEndian);
		s.writeInt32 (kVersion);
		s.writeInt32 (track);
		s.writeRaw (projectId.data (), 16);
		s.writeInt32 (offlineArmed ? 1 : 0);
		s.writeInt32 (take);
		return kResultOk;
	}

private:
	void start (int64 projectTime)
	{
		offlineFlag = offlineTake ? 1 : 0;
		Event e {Event::Start, offlineFlag, 0, take, track, channels (), projectTime, rate, -1.0};
		overflow = !events.push (&e, 1);
		recording = true;
		ui.recFrames = 0;
		ui.recording = true;
	}

	void stop ()
	{
		if (offlineTake)                     // an offline arm is used once
		{
			offlineTake = false;
			offlineArmed = false;
		}
		Event e {Event::Stop, offlineFlag, 0, take, track, channels (), -1, rate, -1.0};
		while (!events.push (&e, 1))         // never lose the end marker; the writer drains within ms
			std::this_thread::yield ();
		recording = false;
		ui.recording = false;
	}

	int32 channels () const { return 2 * (1 + aux); }

	// Interleaves the main input and, for FLLink Stems, every aux input (silence where FL gives no buffer).
	void write (ProcessData& data, int32 from, int32 to, int64 projectTime, int32 flags, double ppq)
	{
		int32 n = to - from, c = channels ();
		if (n <= 0)
			return;
		// Offline the host waits for us, so wait for the writer instead of dropping audio.
		while (offlineTake && (audio.free () < (size_t)n * c || events.free () < 2))
			std::this_thread::sleep_for (std::chrono::microseconds (200));
		if (audio.free () < (size_t)n * c || events.free () < 2)
		{
			overflow = true;
			return;
		}
		float frame[2 * (1 + kStemBuses) * 16];
		for (int32 i = from; i < to;)
		{
			int32 k = std::min (16, to - i);
			for (int32 bus = 0; bus <= aux; ++bus)
			{
				float** in = nullptr;
				int32 inCh = 0;
				if (bus < data.numInputs && data.inputs[bus].channelBuffers32)
				{
					in = data.inputs[bus].channelBuffers32;
					inCh = data.inputs[bus].numChannels;
				}
				for (int32 j = 0; j < k; ++j)
				{
					float l = (inCh > 0 && in[0]) ? in[0][i + j] : 0.f;
					float r = (inCh > 1 && in[1]) ? in[1][i + j] : l;
					frame[c * j + 2 * bus] = l;
					frame[c * j + 2 * bus + 1] = r;
				}
			}
			audio.push (frame, (size_t)k * c);
			i += k;
		}
		Event e {Event::Block, n, flags, take, track, c, projectTime, rate, ppq};
		events.push (&e, 1);
	}

	static std::filesystem::path folder () { return fllinkHome () / "tap"; }

	void writeJson (const std::filesystem::path& base, double r, int64 frames, bool over, bool done, int32 ch,
	                bool off = false)
	{
		auto tmp = base;
		tmp += ".json.tmp";
		if (FILE* f = std::fopen (tmp.string ().c_str (), "wb"))
		{
			std::fprintf (f, "{\"version\": %d, \"rate\": %.0f, \"frames\": %lld, \"channels\": %d, \"overflow\": %s, "
			              "\"done\": %s, \"offline\": %s}", kVersion, r, (long long)frames, (int)ch,
			              over ? "true" : "false", done ? "true" : "false", off ? "true" : "false");
			std::fclose (f);
			auto json = base;
			json += ".json";
			std::error_code ec;
			std::filesystem::rename (tmp, json, ec);
		}
	}

	void writeLoop ()
	{
		std::vector<float> chunk;
		FILE* audioFile = nullptr;
		FILE* indexFile = nullptr;
		FILE* beats = nullptr;
		std::filesystem::path base;
		int64 frames = 0;
		double fileRate = 0;
		int32 fileChannels = 2;
		bool fileOffline = false;
		auto close = [&] (bool done) {
			if (audioFile)
				std::fclose (audioFile);
			if (indexFile)
				std::fclose (indexFile);
			if (beats)
				std::fclose (beats);
			audioFile = indexFile = beats = nullptr;
			if (!base.empty ())
			{
				writeJson (base, fileRate, frames, overflow.load (), done, fileChannels, fileOffline);
				ui.takeFrames = frames;
				ui.takeRate = fileRate;
			}
			base.clear ();
		};
		while (true)
		{
			Event e;
			bool any = false;
			while (events.pop (&e, 1))
			{
				any = true;
				if (e.kind == Event::Start)
				{
					close (true);
					std::error_code ec;
					std::filesystem::create_directories (folder (), ec);
					char name[64];
					std::snprintf (name, sizeof name, "take%d-track%d", (int)e.take, (int)e.track);
					base = folder () / name;
					frames = 0;
					fileRate = e.rate;
					fileChannels = e.channels;
					fileOffline = e.frames == 1;
					auto openPart = [&base] (const char* suffix) {
						std::filesystem::path file = base;
						file += suffix;
						return std::fopen (file.string ().c_str (), "wb");
					};
					audioFile = openPart (".f32");
					indexFile = openPart (".idx");
					beats = openPart (".ppq");
					writeJson (base, fileRate, 0, false, false, fileChannels, fileOffline);
				}
				else if (e.kind == Event::Block)
				{
					chunk.resize ((size_t)e.frames * e.channels);
					size_t got = 0;
					while (got < chunk.size ())           // samples are pushed before their event
						got += audio.pop (chunk.data () + got, chunk.size () - got);
					if (audioFile)
						std::fwrite (chunk.data (), sizeof (float), chunk.size (), audioFile);
					if (indexFile)
					{
						int64 t = e.projectTime;
						int32 rec[2] = {e.frames, e.flags};
						std::fwrite (&t, sizeof t, 1, indexFile);
						std::fwrite (rec, sizeof rec, 1, indexFile);
					}
					if (beats)
						std::fwrite (&e.ppq, sizeof e.ppq, 1, beats);
					frames += e.frames;
				}
				else
					close (true);
			}
			if (!running.load () && !any)
				break;
			if (!any)
				std::this_thread::sleep_for (std::chrono::milliseconds (5));
		}
		close (true);
	}

	TapState ui;
	Ring<float> audio;
	Ring<Event> events;
	std::thread writer, keeper;
	std::atomic<bool> running {false}, overflow {false};
	bool recording = false, offlineArmed = false, offlineTake = false;
	int32 offlineFlag = 0;
	int32 setupMode = kRealtime;          // of the latest ProcessSetup
	int32 take = 0, track = 0, aux = 0;
	double rate = 48000;
	std::string projectId;
};

} // namespace FLLink

BEGIN_FACTORY ("FLLink", "https://github.com/Tim3399/fl-studio-connector", "mailto:git@timratermann.de",
               Steinberg::PFactoryInfo::kUnicode)
DEF_CLASS2 (INLINE_UID_FROM_FUID (FLLink::kTapUID), Steinberg::PClassInfo::kManyInstances, kVstAudioEffectClass,
            "FLLink Tap", Steinberg::Vst::kDistributable, Steinberg::Vst::PlugType::kFxAnalyzer, FLLINK_VERSION_STR,
            kVstVersionString, FLLink::Tap::create)
DEF_CLASS2 (INLINE_UID_FROM_FUID (FLLink::kStemsUID), Steinberg::PClassInfo::kManyInstances, kVstAudioEffectClass,
            "FLLink Stems", Steinberg::Vst::kDistributable, Steinberg::Vst::PlugType::kFxAnalyzer, FLLINK_VERSION_STR,
            kVstVersionString, FLLink::Tap::createStems)
END_FACTORY
