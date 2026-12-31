# Windows x64 packaging

The Windows build produces an x64 application. On a Windows 11 ARM64 VM such as Parallels on Apple silicon, use x64 emulation for both the build interpreter and the application.

The builder checks for standard GIL-enabled CPython 3.12 or 3.13, `sysconfig.get_platform() == 'win-amd64'` and `PyInstaller.PLATFORM == 'Windows-64bit-intel'`. Use matching x64 wheels, FFmpeg, FFprobe and QuickJS. A native ARM64 interpreter needs its own dependency set and packaging process.

Keep the virtual environment and PyInstaller working directory on a Windows-local drive. Use the [build instructions](README.md) to set `-BuildDirectory` when source files live on a shared Mac drive. Verify the extracted ZIP on a Windows machine. Report x64 emulation and native Intel or AMD results separately.
