// The window of FLLink Tap: status, transport, meters, loudness, the job FLLink runs, the latest recording.
#pragma once

#include "pluginterfaces/gui/iplugview.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <filesystem>

namespace FLLink {

// Written by the audio thread, read by the window. Lives as long as the plug-in.
// Fields marked "audio thread" are touched by process() and setupProcessing() only, which never run at the same time.
struct TapState
{
	std::atomic<float> peak[2] {{0.f}, {0.f}};  // highest sample since the window last looked
	std::atomic<bool> recording {false};
	std::atomic<double> contact {0.0};          // wall-clock seconds of the last parameter change from FLLink
	std::atomic<long long> takeFrames {0};      // the plug-in's own latest take, in case FLLink wrote no report
	std::atomic<double> takeRate {0.0};
	std::atomic<long long> recFrames {0};       // frames of the take that is being recorded now

	// transport, from the host's process context
	std::atomic<bool> playing {false};
	std::atomic<double> tempo {0.0}, ppq {-1.0}, barStart {-1.0}, rate {0.0};
	std::atomic<int> sigNum {0}, sigDen {0}, maxBlock {0};

	// loudness (ITU-R BS.1770 K-weighting) in 100 ms blocks: short-term = last 30, momentary = last 4
	static constexpr int kBlocks = 30;
	std::atomic<float> energy[kBlocks] {};      // mean square of the K-weighted signal, L + R
	std::atomic<unsigned> blocks {0};           // blocks written so far; the newest is at (blocks - 1) % kBlocks
	std::atomic<float> correlation {2.f};       // of the last block, -1..1; 2 = too quiet to say
	std::atomic<int> clips {0};                 // times a channel reached 0 dBFS; the window resets it on a click

	void setup (double sampleRate, int maxSamples)
	{
		rate = sampleRate;
		maxBlock = maxSamples;
		blockLen = std::max (1, (int)std::lround (sampleRate * 0.1));
		const double pi = 3.14159265358979323846;
		// pre-filter (high shelf) and RLB high-pass, coefficients for any sample rate as in libebur128
		double f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
		double K = std::tan (pi * f0 / sampleRate), Vh = std::pow (10.0, G / 20.0), Vb = std::pow (Vh, 0.4996667741545416);
		double a0 = 1.0 + K / Q + K * K;
		Biquad shelf {{(Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0},
		              {2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0}};
		f0 = 38.13547087602444;
		Q = 0.5003270373238773;
		K = std::tan (pi * f0 / sampleRate);
		a0 = 1.0 + K / Q + K * K;
		Biquad high {{1.0, -2.0, 1.0}, {2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0}};
		for (int c = 0; c < 2; ++c)
		{
			kw[c][0] = shelf;
			kw[c][1] = high;
			over[c] = false;
		}
		accE = accLR = accLL = accRR = 0.0;
		accN = 0;
	}

	void meter (float** in, int inCh, int frames)
	{
		if (inCh == 0 || !in[0])
			return;
		float* x[2] = {in[0], in[inCh > 1 && in[1] ? 1 : 0]};
		for (int c = 0; c < 2; ++c)
		{
			float m = peak[c].load (std::memory_order_relaxed);
			for (int i = 0; i < frames; ++i)
				m = x[c][i] > m ? x[c][i] : (-x[c][i] > m ? -x[c][i] : m);
			peak[c].store (m, std::memory_order_relaxed);
		}
		for (int i = 0; i < frames; ++i)
		{
			double l = x[0][i], r = x[1][i];
			for (int c = 0; c < 2; ++c)
			{
				bool hot = std::fabs (x[c][i]) >= 1.f;
				if (hot && !over[c])
					clips.fetch_add (1, std::memory_order_relaxed);
				over[c] = hot;
			}
			double kl = kw[0][1].run (kw[0][0].run (l)), kr = kw[1][1].run (kw[1][0].run (r));
			accE += kl * kl + kr * kr;
			accLR += l * r;
			accLL += l * l;
			accRR += r * r;
			if (++accN >= blockLen)
			{
				unsigned b = blocks.load (std::memory_order_relaxed);
				energy[b % kBlocks].store ((float)(accE / accN), std::memory_order_relaxed);
				blocks.store (b + 1, std::memory_order_release);
				double d = std::sqrt (accLL * accRR);
				correlation.store (d > 1e-9 * accN ? (float)(accLR / d) : 2.f, std::memory_order_relaxed);
				accE = accLR = accLL = accRR = 0.0;
				accN = 0;
			}
		}
	}

	// LUFS over the last n blocks (n <= kBlocks); -inf when there is nothing yet
	double lufs (int n) const
	{
		unsigned b = blocks.load (std::memory_order_acquire);
		int have = (int)std::min<unsigned> (b, (unsigned)n);
		if (have == 0)
			return -INFINITY;
		double sum = 0.0;
		for (int i = 0; i < have; ++i)
			sum += energy[(b - 1 - i) % kBlocks].load (std::memory_order_relaxed);
		double ms = sum / have;
		return ms > 1e-12 ? -0.691 + 10.0 * std::log10 (ms) : -INFINITY;
	}

private:
	struct Biquad
	{
		double b[3], a[2];
		double z1 = 0.0, z2 = 0.0;
		double run (double x)
		{
			double y = b[0] * x + z1;
			z1 = b[1] * x - a[0] * y + z2;
			z2 = b[2] * x - a[1] * y;
			return y;
		}
	};
	Biquad kw[2][2] {};                         // audio thread
	bool over[2] {false, false};                // audio thread
	double accE = 0.0, accLR = 0.0, accLL = 0.0, accRR = 0.0;
	int accN = 0, blockLen = 4800;
};

// Returns an IPlugView for the given edit controller (the plug-in itself).
Steinberg::IPlugView* createEditor (void* controller, TapState* state);

// Starts FLLink's connector when it has no heartbeat, the launcher exists and settings.json does not say
// "start_connector": false. At most once a minute across all taps (tap/autostart.txt). Called from a plug-in thread.
bool keepConnectorRunning ();

// tap/alive/<pid>-<id>.txt holds the time; the keeper thread renews it every 2 s, terminate() removes it. A connector
// that FLLink Tap started (--with-tap) ends when no such file is fresh (Tim: it ends with FLLink Tap).
void markAlive (const void* id);
void markGone (const void* id);

// ~/FLLink: the user's home folder as the operating system keeps it (not from environment variables, which any
// parent process may set), "." if it has none. Python's Path.home() names the same folder.
std::filesystem::path fllinkHome ();

} // namespace FLLink
