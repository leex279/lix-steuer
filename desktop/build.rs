fn main() {
    // One look for both: the window uses the stylesheet of the start page.
    let style = "../src/steuer/web/style.css";
    println!("cargo::rerun-if-changed={style}");
    std::fs::copy(style, "ui/style.css").expect("stylesheet of the start page");
    tauri_build::build()
}
