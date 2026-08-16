// jydec.cpp — 剪映（Mac 11.x）草稿文件解密工具
//
// 原理：
//   剪映 Mac 版把草稿 JSON（draft_info.json / draft_meta_info.json 等）
//   以自定义方案（jianying_draft_encrypt_v2）加密保存。剪映自带的
//   Frameworks/libvideoeditor.dylib 里导出了加密/解密实现：
//
//     lvve::EncryptUtils::decrypt(key, data, bool&) -> std::string
//     lvve::EncryptUtils::encrypt(data)              -> std::string
//
//   本工具 dlopen 该 dylib 并直接调用其解密函数，key 传 "{}" 即使用
//   剪映内置的默认密钥（与 Windows 端开源工具 jy-draftc 的做法一致）。
//
// 用法：
//   jydec <input.json> <output.json> [key]
//
// 环境变量：
//   VE_DYLIB  覆盖 dylib 路径（默认 /Applications/VideoFusion-macOS.app/
//             Contents/Frameworks/libvideoeditor.dylib）
//
// 编译：
//   clang++ -std=c++17 -O2 -arch arm64 jydec.cpp -o jydec
//   （运行前设置 DYLD_LIBRARY_PATH=<剪映>/Contents/Frameworks 以解析 @rpath）
//
// 注意：
//   - dylib 会往 stdout 打印初始化日志（"bytenn espresso ..."），
//     解密结果从第一个 '{' 起截取。
//   - 仅用于学习与个人数据管理，请遵守剪映用户协议。

#include <dlfcn.h>

#include <cstdio>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>

// lvve::EncryptUtils::decrypt(std::string const&, std::string const&, bool&)
typedef std::string (*DecryptFn)(const std::string &, const std::string &, bool &);

static const char *kDecrypt =
    "_ZN4lvve12EncryptUtils7decryptERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEES9_Rb";

static std::string read_all(const char *p) {
    std::ifstream f(p, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(f), {});
}

static void write_all(const char *p, const std::string &s) {
    std::ofstream f(p, std::ios::binary);
    f.write(s.data(), static_cast<std::streamsize>(s.size()));
}

int main(int argc, char **argv) {
    if (argc < 3) {
        std::cerr << "usage: jydec <input.json> <output.json> [key]\n";
        return 1;
    }
    const char *dylib = getenv("VE_DYLIB");
    if (!dylib)
        dylib = "/Applications/VideoFusion-macOS.app/Contents/Frameworks/libvideoeditor.dylib";

    void *h = dlopen(dylib, RTLD_NOW | RTLD_LOCAL);
    if (!h) {
        std::cerr << "dlopen failed: " << dlerror() << "\n";
        return 2;
    }
    DecryptFn decrypt = reinterpret_cast<DecryptFn>(dlsym(h, kDecrypt));
    if (!decrypt) {
        std::cerr << "dlsym decrypt failed: " << dlerror() << "\n";
        return 3;
    }

    std::string in = read_all(argv[1]);
    std::string key = argc > 3 ? argv[3] : "{}";
    bool ok = false;
    std::string out = decrypt(key, in, ok);
    if (out.empty()) {
        std::cerr << "decrypt returned empty output\n";
        return 4;
    }
    // dylib 会在 stdout 打印初始化日志，明文 JSON 从第一个 '{' 开始
    std::string::size_type brace = out.find('{');
    if (brace == std::string::npos) {
        std::cerr << "decrypt output does not look like JSON\n";
        return 5;
    }
    std::string json = out.substr(brace);
    write_all(argv[2], json);
    std::cerr << "ok=" << ok << " in=" << in.size() << " out=" << json.size() << "\n";
    return 0;
}
