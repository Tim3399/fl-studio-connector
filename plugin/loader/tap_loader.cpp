// FLLink Tap loader (Windows only).
//
// FL Studio 2026 finds VST3 plug-ins only in C:\Program Files\Common Files\VST3, and only an administrator may write
// there. So that folder holds this small loader, installed once, and the real FLLink Tap lives in the user's folder:
//
//   %USERPROFILE%\FLLink\tap\core\order.txt          one folder name per line, newest first
//   %USERPROFILE%\FLLink\tap\core\<name>\FLLinkTap.vst3\Contents\<arch>-win\FLLinkTap.vst3
//
// The loader loads the first build in order.txt that Windows can load and that exports GetPluginFactory, and hands
// FL that build's factory. The plug-in IDs come from the build itself, so projects keep their FLLink Tap. An update
// writes a NEW folder and puts it first; a build that FL has loaded is never overwritten (Windows locks it), and a
// build that does not load falls back to the one before it. The loader itself does not change between releases.

#include <windows.h>

#include <cstdio>
#include <string>
#include <vector>

namespace {

using FactoryFn = void* (__stdcall*) ();
using BoolFn = bool (__stdcall*) ();

HMODULE core = nullptr;
FactoryFn coreFactory = nullptr;
bool initDone = false;

template <typename T>
T symbol (HMODULE m, const char* name)
{
	return reinterpret_cast<T> (reinterpret_cast<void*> (GetProcAddress (m, name)));
}

#if defined(_M_ARM64) || defined(_M_ARM64EC)
const wchar_t* const kArch = L"arm64-win";
#else
const wchar_t* const kArch = L"x86_64-win";
#endif

std::wstring coreFolder ()
{
	wchar_t home[MAX_PATH] = {};
	DWORD n = GetEnvironmentVariableW (L"USERPROFILE", home, MAX_PATH);
	if (n == 0 || n >= MAX_PATH)
		return {};
	return std::wstring (home) + L"\\FLLink\\tap\\core";
}

std::vector<std::wstring> builds (const std::wstring& folder)
{
	std::vector<std::wstring> names;
	FILE* f = _wfopen ((folder + L"\\order.txt").c_str (), L"rb");
	if (!f)
		return names;
	char line[512];
	while (fgets (line, sizeof (line), f))
	{
		std::string s (line);
		while (!s.empty () && (s.back () == '\n' || s.back () == '\r' || s.back () == ' '))
			s.pop_back ();
		// folder names are plain ASCII (build id and time), never a path: nothing may leave the core folder
		if (s.empty () || s.find_first_of ("\\/:.") != std::string::npos)
			continue;
		names.push_back (std::wstring (s.begin (), s.end ()));
	}
	fclose (f);
	return names;
}

void note (const std::wstring& folder, const std::wstring& name)
{
	// which build FL loaded: FLLink must not delete it, and a live test can see it
	FILE* f = _wfopen ((folder + L"\\loaded-" + std::to_wstring (GetCurrentProcessId ()) + L".txt").c_str (), L"wb");
	if (!f)
		return;
	std::string s (name.begin (), name.end ());
	fputs (s.c_str (), f);
	fclose (f);
}

bool loadCore ()
{
	if (coreFactory)
		return true;
	std::wstring folder = coreFolder ();
	if (folder.empty ())
		return false;
	for (const auto& name : builds (folder))
	{
		std::wstring dll = folder + L"\\" + name + L"\\FLLinkTap.vst3\\Contents\\" + kArch + L"\\FLLinkTap.vst3";
		HMODULE m = LoadLibraryExW (dll.c_str (), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
		if (!m)
			continue;
		auto f = symbol<FactoryFn> (m, "GetPluginFactory");
		if (!f)
		{
			FreeLibrary (m);
			continue;
		}
		auto init = symbol<BoolFn> (m, "InitDll");
		if (init && !init ())
		{
			FreeLibrary (m);
			continue;
		}
		core = m;
		coreFactory = f;
		initDone = init != nullptr;
		note (folder, name);
		return true;
	}
	return false;
}

} // namespace

extern "C" {

__declspec (dllexport) bool __stdcall InitDll ()
{
	return true;    // the build itself is loaded and initialised when FL asks for the factory
}

__declspec (dllexport) bool __stdcall ExitDll ()
{
	if (core)
	{
		auto exit = symbol<BoolFn> (core, "ExitDll");
		if (initDone && exit)
			exit ();
		FreeLibrary (core);
		core = nullptr;
		coreFactory = nullptr;
		initDone = false;
	}
	return true;
}

__declspec (dllexport) void* __stdcall GetPluginFactory ()
{
	return loadCore () ? coreFactory () : nullptr;
}

} // extern "C"
