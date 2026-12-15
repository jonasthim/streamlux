Name: streamlux
Version: %{app_version}
Release: 1
Summary: Native Linux configuration for Elgato Stream Deck
License: MIT AND OFL-1.1
URL: https://github.com/jonasthim/streamlux
BuildArch: noarch
Requires: python3 >= 3.11, python3-gobject, python3-pillow, gtk4, libsoup3, hidapi, libXtst, xdg-utils
Requires: gobject-introspection
Requires: desktop-file-utils, shared-mime-info
Requires: rsvg-pixbuf-loader
Requires: gstreamer1-plugins-base, gstreamer1-plugins-good, gstreamer1-plugin-libav, pipewire-gstreamer, pipewire-utils, wireplumber, tzdata
%global debug_package %{nil}
%global __brp_python_bytecompile %{nil}

%description
Streamlux edits Stream Deck profiles and runs actions locally on Linux.

%install
install -d "%{buildroot}"
cp -a "%{payload}/." "%{buildroot}"

%files
/usr/bin/streamlux
/usr/lib/streamlux
/usr/lib/udev/rules.d/70-streamlux.rules
/usr/share/applications/dev.streamlux.Streamlux.desktop
/usr/share/mime/packages/dev.streamlux.Streamlux.mime.xml
/usr/share/metainfo/dev.streamlux.Streamlux.metainfo.xml
/usr/share/icons/hicolor/scalable/apps/dev.streamlux.Streamlux.svg
%license /usr/share/licenses/streamlux
%doc /usr/share/doc/streamlux
