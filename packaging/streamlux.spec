Name: streamlux
Version: %{app_version}
Release: 1
Summary: Native Linux configuration for Elgato Stream Deck
License: MIT AND OFL-1.1
URL: https://github.com/jonasthim/streamlux
BuildArch: x86_64
Requires: libusb1, systemd-libs, systemd-udev, libX11, libXcursor, libXi, libXrandr, libXfixes, libxkbcommon, libxkbcommon-x11, libwayland-client, libglvnd-glx, libglvnd-egl
Requires: desktop-file-utils, shared-mime-info, xdg-utils, pipewire-utils, wireplumber, tzdata
Recommends: nodejs, xdg-desktop-portal
%global debug_package %{nil}
%global __os_install_post %{nil}

%description
Streamlux edits Stream Deck profiles and runs actions locally on Linux.

%install
install -d "%{buildroot}"
cp -a "%{payload}/." "%{buildroot}"

%files
/usr/bin/streamlux
/usr/lib/udev/rules.d/70-streamlux.rules
/usr/share/applications/dev.streamlux.Streamlux.desktop
/usr/share/mime/packages/dev.streamlux.Streamlux.mime.xml
/usr/share/metainfo/dev.streamlux.Streamlux.metainfo.xml
/usr/share/icons/hicolor/scalable/apps/dev.streamlux.Streamlux.svg
%license /usr/share/licenses/streamlux
%doc /usr/share/doc/streamlux
