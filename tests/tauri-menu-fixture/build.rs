fn main() {
    // Small generated RGBA PNG; no external asset or network fetch.
    let icon: &[u8] = &[137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,0,0,0,16,0,0,0,16,8,6,0,0,0,31,243,255,97,0,0,0,25,73,68,65,84,120,156,99,208,41,189,251,159,18,204,48,106,192,168,1,163,6,12,23,3,0,199,68,125,31,35,173,133,177,0,0,0,0,73,69,78,68,174,66,96,130];
    std::fs::create_dir_all("icons").expect("create fixture icons directory");
    let path = std::path::Path::new("icons/icon.png");
    if !path.exists() {
        std::fs::write(path, icon).expect("create fixture icon");
    }
    tauri_build::build();
}
