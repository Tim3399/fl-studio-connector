// Test host: loads the built FLLinkTap.vst3 and lets it record one take, as FL does, without FL.
//
//   FLLinkTapHost <FLLinkTap.vst3> <take 1..9999> [data|setup]
//
// "data" and "setup" export instead: the Offline switch is set in real time, then the host renders offline and says so in
// ProcessData or only in ProcessSetup, goes back to real time and plays on. Without them it plays 48 kHz stereo in blocks of 480 frames: 2 blocks with the transport stopped, then 20 playing from song
// position 0 (120 BPM), and switches Record off. The take lies where the plug-in always writes it, in
// <home>/FLLink/tap/take<T>-track0.*; tests/test_tap_plugin.py reads it with FLLink's own reader and deletes it.
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivstcomponent.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"
#include "public.sdk/source/vst/hosting/hostclasses.h"
#include "public.sdk/source/vst/hosting/module.h"
#include "public.sdk/source/vst/hosting/parameterchanges.h"

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

using namespace Steinberg;
using namespace Steinberg::Vst;

static constexpr int32 kBlock = 480, kStopped = 2, kPlaying = 20;
static constexpr double kRate = 48000.0;

static int fail (const std::string& what)
{
	std::fprintf (stderr, "%s\n", what.c_str ());
	return 1;
}

static void set (ParameterChanges& changes, ParamID id, double value)
{
	int32 index = 0;
	if (auto* queue = changes.addParameterData (id, index))
		queue->addPoint (0, value, index);
}

int main (int argc, char** argv)
{
	if (argc != 3 && argc != 4)
		return fail ("usage: FLLinkTapHost <FLLinkTap.vst3> <take> [data|setup]");
	const std::string render = argc == 4 ? argv[3] : "";
	std::string error;
	auto module = VST3::Hosting::Module::create (argv[1], error);
	if (!module)
		return fail ("not loaded: " + error);
	IPtr<IComponent> component;
	for (auto& info : module->getFactory ().classInfos ())
		if (info.name () == "FLLink Tap")
			component = module->getFactory ().createInstance<IComponent> (info.ID ());
	if (!component)
		return fail ("FLLink Tap is not in the bundle");
	HostApplication host;
	if (component->initialize (&host) != kResultOk)
		return fail ("initialize failed");
	int result = 0;
	{
		FUnknownPtr<IAudioProcessor> processor (component);
		ProcessSetup setup {kRealtime, kSample32, kBlock, kRate};
		if (!processor || processor->setupProcessing (setup) != kResultOk)
			result = fail ("setupProcessing failed");
		else
		{
			component->setActive (true);
			processor->setProcessing (true);
			std::vector<float> left (kBlock), right (kBlock), outLeft (kBlock), outRight (kBlock);
			float* in[] = {left.data (), right.data ()};
			float* out[] = {outLeft.data (), outRight.data ()};
			AudioBusBuffers input, output;
			input.numChannels = output.numChannels = 2;
			input.channelBuffers32 = in;
			output.channelBuffers32 = out;
			auto restart = [&] (int32 mode) {
				processor->setProcessing (false);
				component->setActive (false);
				setup.processMode = mode;
				processor->setupProcessing (setup);
				component->setActive (true);
				processor->setProcessing (true);
			};
			for (int32 k = 0; k <= kStopped + kPlaying; ++k)        // the last one switches Record off
			{
				if (!render.empty () && k == kStopped)
					restart (kOffline);
				if (!render.empty () && k == kStopped + kPlaying)
					restart (kRealtime);
				bool rendering = setup.processMode == kOffline;
				ParameterChanges changes (3);
				if (k == 0)
				{
					set (changes, 1, std::atoi (argv[2]) / 9999.0);   // Take
					set (changes, 2, 0.0);                            // Track
				}
				if (!render.empty ())
				{
					if (k == 0)
						set (changes, 4, 1.0);                        // Offline
				}
				else if (k == 0 || k == kStopped + kPlaying)
					set (changes, 0, k == 0 ? 1.0 : 0.0);             // Record
				bool playing = k >= kStopped;
				int32 frames = playing ? (k - kStopped) * kBlock : 0;
				for (int32 i = 0; i < kBlock; ++i)
				{
					left[i] = playing ? 0.5f : 0.f;
					right[i] = playing ? -0.25f : 0.f;
				}
				ProcessContext context {};
				context.sampleRate = kRate;
				context.tempo = 120.0;
				context.projectTimeSamples = frames;
				context.projectTimeMusic = frames / kRate * 2.0;
				context.state = ProcessContext::kProjectTimeMusicValid | ProcessContext::kTempoValid |
				                (playing ? (uint32)ProcessContext::kPlaying : 0u);
				ProcessData data;
				data.processMode = rendering && render == "data" ? kOffline : kRealtime;
				data.symbolicSampleSize = kSample32;
				data.numSamples = kBlock;
				data.numInputs = data.numOutputs = 1;
				data.inputs = &input;
				data.outputs = &output;
				data.inputParameterChanges = &changes;
				data.processContext = &context;
				if (processor->process (data) != kResultOk)
					result = fail ("process failed");
			}
			processor->setProcessing (false);
			component->setActive (false);
		}
	}
	component->terminate ();                                   // waits for the writer, so the take is complete
	component = nullptr;
	return result;
}
