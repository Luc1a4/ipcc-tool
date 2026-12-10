// ipccx: extract Apple carrier bundles (iPhone/iPad/Watch/etc.) from an IPSW (local file or URL).
//
// Reads the root filesystem disk image inside the IPSW directly (AEA-encrypted
// or plain UDIF/APFS) with random access, so no mounting is needed and it runs
// on Windows. For URLs only the needed byte ranges are downloaded.
//
// Output: JSON lines on stdout ({"event": ...}), human logs on stderr.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	apfs "github.com/blacktop/go-apfs"
	"github.com/blacktop/go-apfs/pkg/disk/dmg"
	"github.com/blacktop/go-apfs/pkg/disk/gpt"
	"github.com/blacktop/go-apfs/types"
	plist "github.com/blacktop/go-plist"
	lru "github.com/hashicorp/golang-lru/v2"
	"ipcc-tool/ipccx/third_party/aea"
)

const version = "1.0.0"

var out = json.NewEncoder(os.Stdout)
var outMu sync.Mutex

func emit(v map[string]any) {
	outMu.Lock()
	defer outMu.Unlock()
	_ = out.Encode(v)
}

func logf(format string, a ...any) { fmt.Fprintf(os.Stderr, format+"\n", a...) }

// ---------------------------------------------------------------- HTTP range reader

type httpRange struct {
	url      string
	size     int64
	client   *http.Client
	cache    *lru.Cache[int64, []byte]
	mu       sync.Mutex
	requests int
	bytes    int64
}

const blockSize = 1 << 20

func newHTTPRange(url, proxy string) (*httpRange, error) {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	if proxy != "" {
		os.Setenv("HTTPS_PROXY", proxy)
		os.Setenv("HTTP_PROXY", proxy)
	}
	tr.Proxy = http.ProxyFromEnvironment
	c := &http.Client{Transport: tr, Timeout: 120 * time.Second}
	req, err := http.NewRequest("HEAD", url, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept-Encoding", "identity")
	resp, err := c.Do(req)
	if err != nil {
		c.CloseIdleConnections()
		return nil, err
	}
	resp.Body.Close()
	if resp.StatusCode != 200 || resp.ContentLength <= 0 {
		c.CloseIdleConnections()
		return nil, fmt.Errorf("HEAD %s: status %d, length %d", url, resp.StatusCode, resp.ContentLength)
	}
	cache, _ := lru.New[int64, []byte](256)
	return &httpRange{url: url, size: resp.ContentLength, client: c, cache: cache}, nil
}

func (h *httpRange) fetch(idx int64) ([]byte, error) {
	if b, ok := h.cache.Get(idx); ok {
		return b, nil
	}
	start := idx * blockSize
	length := min(int64(blockSize), h.size-start)
	end := start + length - 1
	rangePrefix := fmt.Sprintf("bytes %d-%d/", start, end)
	wantRange := fmt.Sprintf("%s%d", rangePrefix, h.size)
	req, err := http.NewRequest("GET", h.url, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Range", fmt.Sprintf("bytes=%d-%d", start, end))
	req.Header.Set("Accept-Encoding", "identity")
	var lastErr error
	for attempt := 0; attempt < 5; attempt++ {
		if attempt > 0 {
			time.Sleep(time.Duration(attempt) * time.Second)
		}
		resp, err := h.client.Do(req)
		if err != nil {
			lastErr = err
			continue
		}
		if resp.StatusCode != http.StatusPartialContent {
			resp.Body.Close()
			lastErr = fmt.Errorf("range %d-%d: status %d", start, end, resp.StatusCode)
			if resp.StatusCode >= 500 || resp.StatusCode == 429 || resp.StatusCode == 408 {
				continue
			}
			return nil, lastErr
		}
		if got := resp.Header.Get("Content-Range"); !strings.EqualFold(got, wantRange) && !strings.EqualFold(got, rangePrefix+"*") {
			resp.Body.Close()
			return nil, fmt.Errorf("unexpected Content-Range %q, want %q", got, wantRange)
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, length+1))
		resp.Body.Close()
		if err != nil || int64(len(data)) != length {
			lastErr = fmt.Errorf("range %d-%d: status %d, got %d bytes, err %v", start, end, resp.StatusCode, len(data), err)
			continue
		}
		h.mu.Lock()
		h.requests++
		h.bytes += int64(len(data))
		h.mu.Unlock()
		h.cache.Add(idx, data)
		return data, nil
	}
	return nil, lastErr
}

func (h *httpRange) ReadAt(p []byte, off int64) (int, error) {
	if off < 0 {
		return 0, fmt.Errorf("negative read offset: %d", off)
	}
	if len(p) == 0 {
		return 0, nil
	}
	if off >= h.size {
		return 0, io.EOF
	}
	n := 0
	for n < len(p) && off < h.size {
		idx := off / blockSize
		b, err := h.fetch(idx)
		if err != nil {
			return n, err
		}
		c := copy(p[n:], b[off-idx*blockSize:])
		n += c
		off += int64(c)
	}
	if n < len(p) {
		return n, io.EOF
	}
	return n, nil
}

// ---------------------------------------------------------------- IPSW helpers

type sourceInfo struct {
	ProductVersion string   `json:"product_version"`
	BuildVersion   string   `json:"build_version"`
	Devices        []string `json:"devices"`
	OSImage        string   `json:"os_image"`
}

func readZipFile(f *zip.File) ([]byte, error) {
	rc, err := f.Open()
	if err != nil {
		return nil, err
	}
	defer rc.Close()
	return io.ReadAll(io.LimitReader(rc, 64<<20))
}

func findFile(zr *zip.Reader, name string) *zip.File {
	for _, f := range zr.File {
		if f.Name == name {
			return f
		}
	}
	return nil
}

func inspect(zr *zip.Reader) (sourceInfo, error) {
	var info sourceInfo
	if f := findFile(zr, "BuildManifest.plist"); f != nil {
		if data, err := readZipFile(f); err == nil {
			var bm struct {
				ProductVersion        string
				ProductBuildVersion   string
				SupportedProductTypes []string
				BuildIdentities       []struct {
					Manifest map[string]struct {
						Info map[string]any
					}
				}
			}
			if _, err := plist.Unmarshal(data, &bm); err == nil {
				info.ProductVersion = bm.ProductVersion
				info.BuildVersion = bm.ProductBuildVersion
				info.Devices = bm.SupportedProductTypes
				for _, bi := range bm.BuildIdentities {
					if osm, ok := bi.Manifest["OS"]; ok {
						if p, ok := osm.Info["Path"].(string); ok && p != "" && findFile(zr, p) != nil {
							info.OSImage = p
							break
						}
					}
				}
			}
		}
	}
	if info.OSImage == "" {
		// fallback: largest disk image in the archive
		var best *zip.File
		for _, f := range zr.File {
			n := strings.ToLower(f.Name)
			if strings.HasSuffix(n, ".dmg") || strings.HasSuffix(n, ".dmg.aea") {
				if best == nil || f.UncompressedSize64 > best.UncompressedSize64 {
					best = f
				}
			}
		}
		if best == nil {
			return info, fmt.Errorf("no filesystem disk image found in IPSW")
		}
		info.OSImage = best.Name
	}
	return info, nil
}

func apfsPartition(source io.ReaderAt, size int64) (io.ReaderAt, int64, error) {
	var header gpt.Header
	if err := binary.Read(io.NewSectionReader(source, gpt.SectorSize, gpt.SectorSize), binary.LittleEndian, &header); err != nil {
		return source, size, nil
	}
	if string(header.Signature[:]) != gpt.Signature {
		return source, size, nil
	}
	sectors := uint64(size / gpt.SectorSize)
	if header.EntriesStart >= sectors || header.EntriesCount > 4096 || header.EntriesSize < 128 || header.EntriesSize > 4096 {
		return nil, 0, fmt.Errorf("unsupported GPT table")
	}
	table := make([]byte, header.EntriesCount*header.EntriesSize)
	if _, err := source.ReadAt(table, int64(header.EntriesStart*gpt.SectorSize)); err != nil {
		return nil, 0, err
	}
	for ; len(table) > 0; table = table[header.EntriesSize:] {
		var p gpt.Partition
		if err := binary.Read(bytes.NewReader(table), binary.LittleEndian, &p); err != nil {
			return nil, 0, err
		}
		if p.Type.String() != gpt.Apple_APFS {
			continue
		}
		if p.StartingLBA > p.EndingLBA || p.EndingLBA >= sectors {
			return nil, 0, fmt.Errorf("invalid APFS GPT partition")
		}
		sz := int64((p.EndingLBA - p.StartingLBA + 1) * gpt.SectorSize)
		return io.NewSectionReader(source, int64(p.StartingLBA*gpt.SectorSize), sz), sz, nil
	}
	return nil, 0, fmt.Errorf("no APFS partition in GPT")
}

func openFS(zr *zip.Reader, ra io.ReaderAt, member *zip.File, aeaKey, proxy string, insecure bool) (*apfs.Reader, func(), error) {
	cleanup := func() {}
	var source io.ReaderAt
	var size int64
	if member.Method == zip.Store {
		off, err := member.DataOffset()
		if err != nil {
			return nil, cleanup, err
		}
		size = int64(member.UncompressedSize64)
		source = io.NewSectionReader(ra, off, size)
	} else {
		// Deflated member (some older IPSWs): spill it to a temp file.
		logf("disk image is compressed inside the zip; extracting to a temporary file (%d MB)...", member.UncompressedSize64>>20)
		tmp, err := os.CreateTemp("", "ipccx-*.dmg")
		if err != nil {
			return nil, cleanup, err
		}
		cleanup = func() { tmp.Close(); os.Remove(tmp.Name()) }
		rc, err := member.Open()
		if err != nil {
			return nil, cleanup, err
		}
		n, err := io.Copy(tmp, rc)
		rc.Close()
		if err != nil {
			return nil, cleanup, err
		}
		source, size = tmp, n
	}
	magic := make([]byte, 4)
	if _, err := source.ReadAt(magic, 0); err != nil {
		return nil, cleanup, err
	}
	if string(magic) == "AEA1" {
		emit(map[string]any{"event": "status", "message": "decrypting AEA image (fetching key)"})
		var key []byte
		var err error
		if aeaKey != "" {
			key, err = base64.StdEncoding.DecodeString(strings.TrimPrefix(aeaKey, "base64:"))
		} else {
			md, e := aea.ReadMetadata(source, size)
			if e != nil {
				return nil, cleanup, e
			}
			key, err = md.SymmetricKey(nil, "", proxy, insecure)
		}
		if err != nil {
			return nil, cleanup, fmt.Errorf("resolve AEA key: %w", err)
		}
		r, err := aea.NewReader(source, size, key)
		if err != nil {
			return nil, cleanup, err
		}
		source, size = r, r.Size()
	}
	if size >= 512 {
		footer := make([]byte, 4)
		if _, err := source.ReadAt(footer, size-512); err == nil && string(footer) == "koly" {
			img, err := dmg.NewDMG(io.NewSectionReader(source, 0, size))
			if err != nil {
				return nil, cleanup, err
			}
			if err := img.Load(); err != nil {
				return nil, cleanup, err
			}
			if os.Getenv("IPCCX_DEBUG") != "" {
				for _, n := range img.PartitionNames() {
					logf("dmg partition: %s", n)
				}
			}
			source, size = img, int64(img.GetSize())
		}
	}
	source, size, err := apfsPartition(source, size)
	if err != nil {
		return nil, cleanup, err
	}
	fsr, err := apfs.OpenReader(source, size)
	if err != nil {
		return nil, cleanup, fmt.Errorf("open APFS (very old HFS+ firmwares are not supported): %w", err)
	}
	return fsr, cleanup, nil
}

// ---------------------------------------------------------------- extraction

type extractor struct {
	fs     *apfs.Reader
	output *os.Root
	files  int
	errors []string
}

func (e *extractor) fail(msg string) {
	e.errors = append(e.errors, msg)
	emit(map[string]any{"event": "warning", "message": msg})
}

// resolve follows symlinks (absolute or relative) for an image path.
func (e *extractor) resolve(p string, depth int) (apfs.Entry, string, error) {
	if depth > 16 {
		return apfs.Entry{}, p, fmt.Errorf("too many symlinks: %s", p)
	}
	parts := strings.Split(strings.Trim(p, "/"), "/")
	cur := "/"
	for i, name := range parts {
		next := path.Join(cur, name)
		ent, err := e.fs.Lookup(next)
		if err != nil {
			return ent, next, err
		}
		if ent.Type == uint16(types.DT_LNK) {
			target, err := e.fs.Readlink(ent.ID)
			if err != nil {
				return ent, next, err
			}
			target = strings.TrimRight(target, "\x00")
			if !strings.HasPrefix(target, "/") {
				target = path.Join(cur, target)
			}
			rest := strings.Join(parts[i+1:], "/")
			return e.resolve(path.Join(target, rest), depth+1)
		}
		cur = next
	}
	ent, err := e.fs.Lookup(cur)
	return ent, cur, err
}

func (e *extractor) writeFile(id uint64, dest string) error {
	f, err := e.fs.OpenFileID(id)
	if err != nil {
		return err
	}
	tmp := filepath.Join(filepath.Dir(dest), ".ipccx-"+rand.Text()+".part")
	o, err := e.output.OpenFile(tmp, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0666)
	if err != nil {
		return err
	}
	n, err := io.Copy(o, io.NewSectionReader(f, 0, f.Size))
	if closeErr := o.Close(); err == nil {
		err = closeErr
	}
	if err == nil && n != f.Size {
		err = io.ErrUnexpectedEOF
	}
	if err == nil {
		err = e.output.Rename(tmp, dest)
	}
	if err != nil {
		e.output.Remove(tmp)
		return err
	}
	e.files++
	return nil
}

// copyTree copies image directory imgPath (inode id) into dest, dereferencing symlinks.
func (e *extractor) copyTree(id uint64, imgPath, dest string, depth int) {
	if depth > 32 {
		e.fail("depth limit at " + imgPath)
		return
	}
	entries, err := e.fs.ReadDirID(id)
	if err != nil {
		e.fail(fmt.Sprintf("read dir %s: %v", imgPath, err))
		return
	}
	if err := e.output.MkdirAll(dest, 0755); err != nil {
		e.fail(err.Error())
		return
	}
	for _, ent := range entries {
		name := safeName(ent.Name)
		if name == "" {
			e.fail(fmt.Sprintf("invalid entry name in %s: %q", imgPath, ent.Name))
			continue
		}
		ip := path.Join(imgPath, ent.Name)
		dp := filepath.Join(dest, name)
		switch ent.Type {
		case uint16(types.DT_DIR):
			e.copyTree(ent.ID, ip, dp, depth+1)
		case uint16(types.DT_REG):
			if err := e.writeFile(ent.ID, dp); err != nil {
				e.fail(fmt.Sprintf("%s: %v", ip, err))
			}
		case uint16(types.DT_LNK):
			target, rp, err := e.resolve(ip, 0)
			if err != nil {
				e.fail(fmt.Sprintf("symlink %s: %v", ip, err))
				continue
			}
			if target.Type == uint16(types.DT_DIR) {
				e.copyTree(target.ID, rp, dp, depth+1)
			} else if target.Type == uint16(types.DT_REG) {
				if err := e.writeFile(target.ID, dp); err != nil {
					e.fail(fmt.Sprintf("%s -> %s: %v", ip, rp, err))
				}
			}
		}
	}
}

var nameReplacer = strings.NewReplacer("<", "_", ">", "_", ":", "_", "\"", "_", "|", "_", "?", "_", "*", "_", "\\", "_")

func safeName(n string) string {
	n = nameReplacer.Replace(n)
	if strings.ContainsAny(n, "/\x00") || strings.HasSuffix(n, ".") || strings.HasSuffix(n, " ") || !filepath.IsLocal(n) {
		return ""
	}
	return n
}

func main() {
	in := flag.String("i", "", "IPSW path or https URL")
	outDir := flag.String("o", "carrier_bundles", "output directory")
	root := flag.String("root", "", "carrier bundle directory inside the image (default: auto-detect)")
	only := flag.String("only", "", "comma separated bundle names to extract (default: all)")
	listOnly := flag.Bool("list", false, "only list bundle names, do not extract")
	aeaKey := flag.String("key", "", "AEA key (base64) if known")
	proxy := flag.String("proxy", "", "HTTP(S) proxy")
	insecure := flag.Bool("insecure", false, "skip TLS verification for key fetch")
	showVer := flag.Bool("version", false, "print version")
	flag.Parse()
	if *showVer {
		fmt.Println("ipccx", version)
		return
	}
	if *in == "" {
		fmt.Fprintln(os.Stderr, "usage: ipccx -i <firmware.ipsw | https://...ipsw> [-o outdir] [-list] [-only A.bundle,B.bundle]")
		os.Exit(2)
	}
	if err := run(*in, *outDir, *root, *only, *listOnly, *aeaKey, *proxy, *insecure); err != nil {
		emit(map[string]any{"event": "error", "message": err.Error()})
		logf("error: %v", err)
		os.Exit(1)
	}
}

func run(in, outDir, root, only string, listOnly bool, aeaKey, proxy string, insecure bool) error {
	var ra io.ReaderAt
	var size int64
	var hr *httpRange
	if strings.HasPrefix(in, "http://") || strings.HasPrefix(in, "https://") {
		var err error
		hr, err = newHTTPRange(in, proxy)
		if err != nil {
			return err
		}
		ra, size = hr, hr.size
		defer hr.client.CloseIdleConnections()
		defer func() {
			emit(map[string]any{"event": "stats", "requests": hr.requests, "downloaded": hr.bytes, "ipsw_size": hr.size})
		}()
	} else {
		f, err := os.Open(in)
		if err != nil {
			return err
		}
		defer f.Close()
		st, err := f.Stat()
		if err != nil {
			return err
		}
		ra, size = f, st.Size()
	}
	zr, err := zip.NewReader(ra, size)
	if err != nil {
		return fmt.Errorf("not a valid IPSW/zip: %w", err)
	}
	info, err := inspect(zr)
	if err != nil {
		return err
	}
	emit(map[string]any{"event": "info", "info": info})
	member := findFile(zr, info.OSImage)
	fsr, cleanup, err := openFS(zr, ra, member, aeaKey, proxy, insecure)
	defer cleanup()
	if err != nil {
		return err
	}
	if os.Getenv("IPCCX_DEBUG") != "" {
		ents, err := fsr.ReadDirID(types.ROOT_DIR_INO_NUM)
		logf("root entries: %d err=%v", len(ents), err)
		for _, e := range ents {
			logf("  %s %d %d", e.Name, e.ID, e.Type)
		}
	}
	ex := &extractor{fs: fsr}
	if ls := os.Getenv("IPCCX_LS"); ls != "" {
		ent, _, err := ex.resolve(ls, 0)
		if err != nil {
			return err
		}
		ents, err := fsr.ReadDirID(ent.ID)
		for _, e := range ents {
			logf("ls %s type=%d id=%d", e.Name, e.Type, e.ID)
		}
		return err
	}
	var dirEnt apfs.Entry
	var rootPath string
	if root != "" {
		dirEnt, rootPath, err = ex.resolve(root, 0)
		if err != nil {
			return fmt.Errorf("carrier bundle directory %s not found: %w", root, err)
		}
	} else {
		const carrierBase = "/System/Library/Carrier Bundles"
		preferred := []string{}
		for _, d := range info.Devices {
			switch {
			case strings.HasPrefix(d, "Watch"):
				preferred = append(preferred, carrierBase+"/Watch")
			case strings.HasPrefix(d, "iPad"):
				preferred = append(preferred, carrierBase+"/iPad")
			case strings.HasPrefix(d, "iPhone"):
				preferred = append(preferred, carrierBase+"/iPhone")
			}
		}
		preferred = append(preferred, carrierBase+"/iPhone", carrierBase+"/iPad", carrierBase+"/Watch")
		seen := map[string]bool{}
		var lastErr error
		found := false
		for _, cand := range preferred {
			if seen[cand] {
				continue
			}
			seen[cand] = true
			if ent, rp, e := ex.resolve(cand, 0); e == nil {
				dirEnt, rootPath = ent, rp
				found = true
				break
			} else {
				lastErr = fmt.Errorf("carrier bundle directory %s not found: %w", cand, e)
			}
		}
		if !found {
			// Dynamically discover any subdirectory under /System/Library/Carrier Bundles
			if baseEnt, basePath, e := ex.resolve(carrierBase, 0); e == nil {
				if subEnts, e2 := fsr.ReadDirID(baseEnt.ID); e2 == nil {
					for _, se := range subEnts {
						if se.Type != uint16(types.DT_DIR) && se.Type != uint16(types.DT_LNK) {
							continue
						}
						cand := path.Join(basePath, se.Name)
						if ent, rp, e3 := ex.resolve(cand, 0); e3 == nil && ent.Type == uint16(types.DT_DIR) {
							dirEnt, rootPath = ent, rp
							found = true
							break
						}
					}
				}
			}
		}
		if !found {
			return lastErr
		}
	}
	entries, err := fsr.ReadDirID(dirEnt.ID)
	if err != nil {
		return err
	}
	sort.Slice(entries, func(i, j int) bool { return strings.ToLower(entries[i].Name) < strings.ToLower(entries[j].Name) })
	want := map[string]bool{}
	for _, n := range strings.Split(only, ",") {
		if n = strings.TrimSpace(n); n != "" {
			want[n] = true
		}
	}
	type bundle struct {
		Name    string `json:"name"`
		AliasOf string `json:"alias_of,omitempty"`
	}
	var bundles []bundle
	for _, ent := range entries {
		if !strings.HasSuffix(ent.Name, ".bundle") {
			continue
		}
		b := bundle{Name: ent.Name}
		if ent.Type == uint16(types.DT_LNK) {
			if t, err := fsr.Readlink(ent.ID); err == nil {
				b.AliasOf = path.Base(strings.TrimRight(t, "\x00/"))
			}
		}
		bundles = append(bundles, b)
	}
	emit(map[string]any{"event": "bundles", "count": len(bundles), "bundles": bundles})
	if listOnly {
		emit(map[string]any{"event": "done", "files": 0, "errors": []string{}})
		return nil
	}
	if err := os.MkdirAll(outDir, 0755); err != nil {
		return err
	}
	ex.output, err = os.OpenRoot(outDir)
	if err != nil {
		return err
	}
	defer ex.output.Close()
	done := 0
	for _, b := range bundles {
		if len(want) > 0 && !want[b.Name] {
			continue
		}
		if b.AliasOf != "" && len(want) == 0 {
			continue // aliases point to bundles that are extracted anyway
		}
		name := safeName(b.Name)
		if name == "" {
			ex.fail(fmt.Sprintf("invalid bundle name: %q", b.Name))
			continue
		}
		ip := path.Join(rootPath, b.Name)
		tgt, rp, err := ex.resolve(ip, 0)
		if err != nil || tgt.Type != uint16(types.DT_DIR) {
			ex.fail(fmt.Sprintf("bundle %s: cannot resolve (%v)", b.Name, err))
			continue
		}
		before := len(ex.errors)
		ex.copyTree(tgt.ID, rp, name, 0)
		done++
		emit(map[string]any{"event": "bundle", "name": b.Name, "index": done, "ok": len(ex.errors) == before})
	}
	if ex.errors == nil {
		ex.errors = []string{}
	}
	emit(map[string]any{"event": "done", "bundles_extracted": done, "files": ex.files, "errors": ex.errors, "out": outDir})
	return nil
}
