// The small window of FLLink Tap: status light, L/R meters with peak hold, the latest recording.
#pragma once

#include "pluginterfaces/gui/iplugview.h"

#include <atomic>

namespace FLLink {

// Written by the audio thread, read by the window. Lives as long as the plug-in.
struct TapState
{
	std::atomic<float> peak[2] {{0.f}, {0.f}};  // highest sample since the window last looked
	std::atomic<bool> recording {false};
	std::atomic<double> contact {0.0};          // wall-clock seconds of the last parameter change from FLLink
	std::atomic<long long> takeFrames {0};      // the plug-in's own latest take, in case FLLink wrote no report
	std::atomic<double> takeRate {0.0};

	void meter (float** in, int inCh, int frames)
	{
		for (int c = 0; c < 2; ++c)
		{
			float* x = in[inCh > c ? c : 0];
			if (inCh == 0 || !x)
				return;
			float m = peak[c].load (std::memory_order_relaxed);
			for (int i = 0; i < frames; ++i)
				m = x[i] > m ? x[i] : (-x[i] > m ? -x[i] : m);
			peak[c].store (m, std::memory_order_relaxed);
		}
	}
};

// Returns an IPlugView for the given edit controller (the plug-in itself).
Steinberg::IPlugView* createEditor (void* controller, TapState* state);

} // namespace FLLink
