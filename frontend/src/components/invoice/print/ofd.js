// =====================================================
// OFD Client — Pure frontend OFD parser & SVG renderer
// =====================================================
// Ported from invoice-engine/src/lib.rs (Rust)
// ZIP: JSZip | XML: DOMParser | SVG: string concat (same as Rust)
//
// Produces SVG pages from OFD (Open Fixed-layout Document) files.
// OFD = ZIP containing XML page descriptions + image resources (GB/T 33190-2016).

import { parseXml } from './xml'


var OFD_SVG_SCALE = 3.5;

// =====================================================
// Helpers
// =====================================================

function _attr(el, name) {
  if (!el || !el.getAttribute) return null;
  return el.getAttribute(name);
}

function _parseF4(s) {
  if (!s) return null;
  var parts = s.trim().split(/\s+/);
  if (parts.length >= 4) return [parseFloat(parts[0]), parseFloat(parts[1]), parseFloat(parts[2]), parseFloat(parts[3])];
  return null;
}

function _parseF6(s) {
  if (!s) return null;
  var parts = s.trim().split(/\s+/);
  if (parts.length >= 6) return [parseFloat(parts[0]), parseFloat(parts[1]), parseFloat(parts[2]), parseFloat(parts[3]), parseFloat(parts[4]), parseFloat(parts[5])];
  return null;
}

function _parseColor(s) {
  if (!s) return null;
  var parts = s.trim().split(/\s+/);
  if (parts.length >= 3) return [parseInt(parts[0]) & 0xFF, parseInt(parts[1]) & 0xFF, parseInt(parts[2]) & 0xFF];
  return null;
}

function _parseDeltaX(s) {
  if (!s) return [];
  var tokens = s.trim().split(/\s+/);
  var result = [];
  var i = 0;
  while (i < tokens.length) {
    if (tokens[i] === 'g' && i + 2 < tokens.length) {
      // Group format: g count value [extra_value...]
      var count = parseInt(tokens[i + 1]);
      var val = parseFloat(tokens[i + 2]);
      if (!isNaN(count) && !isNaN(val)) {
        for (var gi = 0; gi < Math.min(count, 100000); gi++) result.push(val);
        i += 3;
        // Check if there's an extra value after the group
        if (i < tokens.length && tokens[i] !== 'g') {
          var extra = parseFloat(tokens[i]);
          if (!isNaN(extra)) {
            result.push(extra);
            i += 1;
          }
        }
      } else {
        i += 1;
      }
    } else {
      var v = parseFloat(tokens[i]);
      if (!isNaN(v)) result.push(v);
      i += 1;
    }
  }
  return result;
}

function _fillAttr(color, alpha) {
  if (color) {
    var a = alpha != null ? (alpha / 255).toFixed(2) : null;
    if (a && a !== '1.00') return ' fill="rgba(' + color[0] + ',' + color[1] + ',' + color[2] + ',' + a + ')"';
    return ' fill="rgb(' + color[0] + ',' + color[1] + ',' + color[2] + ')"';
  }
  if (alpha != null) return ' fill="rgba(0,0,0,' + (alpha / 255).toFixed(2) + ')"';
  return '';
}

function _strokeAttr(color, alpha) {
  if (color) {
    var a = alpha != null ? (alpha / 255).toFixed(2) : null;
    if (a && a !== '1.00') return ' stroke="rgba(' + color[0] + ',' + color[1] + ',' + color[2] + ',' + a + ')"';
    return ' stroke="rgb(' + color[0] + ',' + color[1] + ',' + color[2] + ')"';
  }
  if (alpha != null) return ' stroke="rgba(0,0,0,' + (alpha / 255).toFixed(2) + ')"';
  return '';
}

function _escXml(s) {
  return (s == null ? '' : String(s)).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function _escXmlAttr(s) {
  return _escXml(s).replace(/"/g, '&quot;');
}

// =====================================================
// OFD AbbreviatedData → SVG path
// =====================================================

function _ofdPathToSvg(data) {
  if (!data) return '';
  var tokens = data.trim().split(/\s+/);
  var svg = '';
  var i = 0;
  while (i < tokens.length) {
    switch (tokens[i]) {
      case 'M':
        if (i + 2 < tokens.length) { svg += 'M ' + tokens[i+1] + ' ' + tokens[i+2] + ' '; i += 3; }
        else i++;
        break;
      case 'L':
        if (i + 2 < tokens.length) { svg += 'L ' + tokens[i+1] + ' ' + tokens[i+2] + ' '; i += 3; }
        else i++;
        break;
      case 'C': case 'B':
        if (i + 6 < tokens.length) { svg += 'C ' + tokens[i+1] + ' ' + tokens[i+2] + ' ' + tokens[i+3] + ' ' + tokens[i+4] + ' ' + tokens[i+5] + ' ' + tokens[i+6] + ' '; i += 7; }
        else i++;
        break;
      case 'Q':
        if (i + 4 < tokens.length) { svg += 'Q ' + tokens[i+1] + ' ' + tokens[i+2] + ' ' + tokens[i+3] + ' ' + tokens[i+4] + ' '; i += 5; }
        else i++;
        break;
      case 'A':
        if (i + 7 < tokens.length) { svg += 'A ' + tokens[i+1] + ' ' + tokens[i+2] + ' ' + tokens[i+3] + ' ' + tokens[i+4] + ' ' + tokens[i+5] + ' ' + tokens[i+6] + ' ' + tokens[i+7] + ' '; i += 8; }
        else i++;
        break;
      case 'S':
        if (i + 4 < tokens.length) { svg += 'S ' + tokens[i+1] + ' ' + tokens[i+2] + ' ' + tokens[i+3] + ' ' + tokens[i+4] + ' '; i += 5; }
        else i++;
        break;
      case 'Z': case 'z':
        svg += 'Z'; i++;
        break;
      default: i++;
    }
  }
  return svg;
}

// =====================================================
// SVG builders
// =====================================================

function _buildSvgText(t, scaleX, scaleY) {
  if (!t.text) return '';

  var fontSize = t.size;
  var bold = t.weight >= 700 ? ' font-weight="bold"' : '';

  var text = t.text;
  var hasDelta = t.deltaX.length > 0 && text.length > 1;
  var fillStr = _fillAttr(t.fillColor || (t.layerDrawParam ? null : [0, 0, 0]), t.alpha);
  var strokeStr = t.strokeColor ? _strokeAttr(t.strokeColor, t.alpha) : '';

  // CTM transform: translate to boundary origin, apply matrix, then text at local coords
  if (t.ctm) {
    var baseX = t.textX * scaleX;
    var baseY = t.textY * scaleY;
    var content;
    if (hasDelta) {
      var chars = Array.from(text);
      content = '<tspan x="' + baseX.toFixed(4) + '">' + _escXml(chars[0]) + '</tspan>';
      var xPos = baseX;
      for (var ci = 1; ci < chars.length; ci++) {
        var dx = ci - 1 < t.deltaX.length ? t.deltaX[ci - 1] : (t.deltaX[t.deltaX.length - 1] || fontSize);
        xPos += dx * scaleX;
        content += '<tspan x="' + xPos.toFixed(4) + '">' + _escXml(chars[ci]) + '</tspan>';
      }
    } else {
      content = _escXml(text);
    }
    return '<text transform="translate(' + (t.boundary[0] * scaleX).toFixed(4) + ',' + (t.boundary[1] * scaleY).toFixed(4) + ') matrix(' +
      t.ctm[0] + ',' + t.ctm[1] + ',' + t.ctm[2] + ',' + t.ctm[3] + ',' +
      (t.ctm[4] * scaleX).toFixed(4) + ',' + (t.ctm[5] * scaleY).toFixed(4) + ')"' +
      ' x="' + baseX.toFixed(4) + '" y="' + baseY.toFixed(4) + '"' +
      ' font-family="SI Sans"' +
      ' font-size="' + (fontSize * scaleX).toFixed(2) + '"' + bold + fillStr + strokeStr + '>' +
      content + '</text>';
  }

  // Normal: position = Boundary + TextCode offset (absolute SVG coords, no Y-flip needed)
  var baseX = (t.boundary[0] + t.textX) * scaleX;
  var baseY = (t.boundary[1] + t.textY) * scaleY;
  var content;
  if (hasDelta) {
    var chars = Array.from(text);
    content = '<tspan x="' + baseX.toFixed(4) + '">' + _escXml(chars[0]) + '</tspan>';
    var xPos = baseX;
    for (var ci = 1; ci < chars.length; ci++) {
      var dx = ci - 1 < t.deltaX.length ? t.deltaX[ci - 1] : (t.deltaX[t.deltaX.length - 1] || fontSize);
      xPos += dx * scaleX;
      content += '<tspan x="' + xPos.toFixed(4) + '">' + _escXml(chars[ci]) + '</tspan>';
    }
  } else {
    content = _escXml(text);
  }

  return '<text x="' + baseX.toFixed(4) + '" y="' + baseY.toFixed(4) + '"' +
    ' font-family="SI Sans"' +
    ' font-size="' + (fontSize * scaleX).toFixed(2) + '"' + bold + fillStr + strokeStr + '>' +
    content + '</text>';
}

function _buildSvgPath(p, scale) {
  if (!p.abbreviatedData) return '';
  var svgD = _ofdPathToSvg(p.abbreviatedData);
  if (!svgD) return '';

  var tx = p.boundary[0] * scale;
  var ty = p.boundary[1] * scale;

  var attrs = ' transform="translate(' + tx.toFixed(4) + ',' + ty.toFixed(4) + ') scale(' + scale.toFixed(4) + ')"';
  attrs += ' stroke-width="' + p.lineWidth.toFixed(4) + '"';
  if (p.fill) attrs += ' fill-rule="nonzero"';
  var strokeColor = p.strokeColor || [0, 0, 0];
  attrs += _strokeAttr(strokeColor, p.alpha);
  if (p.fill) {
    if (p.fillColor) {
      attrs += _fillAttr(p.fillColor, p.alpha);
    } else {
      attrs += ' fill="none"';
    }
  } else {
    attrs += ' fill="none"';
  }

  return '<g' + attrs + '><path d="' + _escXmlAttr(svgD) + '"/></g>';
}

function _buildSvgImage(img, imageData, scale) {
  var dataUrl = imageData[img.resourceId];
  if (!dataUrl) return '';

  var ix = img.boundary[0] * scale;
  var iy = img.boundary[1] * scale;
  var iw = img.boundary[2] * scale;
  var ih = img.boundary[3] * scale;

  var attrs = ' x="' + ix.toFixed(2) + '" y="' + iy.toFixed(2) + '" width="' + iw.toFixed(2) + '" height="' + ih.toFixed(2) + '"';
  if (img.alpha != null) attrs += ' opacity="' + (img.alpha / 255).toFixed(3) + '"';

  return '<image href="' + _escXmlAttr(dataUrl) + '"' + attrs + '/>';
}

// =====================================================
// XML Parsers (using DOMParser)
// =====================================================

function _parseOfdContent(xml) {
  var textObjs = [];
  var pathObjs = [];
  var imgObjs = [];

  var doc = parseXml(xml);
  var layers = doc.getElementsByTagNameNS('*', 'Layer');

  for (var li = 0; li < layers.length; li++) {
    var layer = layers[li];
    var layerDp = _attr(layer, 'DrawParam');
    var layerDpId = layerDp ? parseInt(layerDp) : null;

    for (var child = layer.firstChild; child; child = child.nextSibling) {
      if (child.nodeType !== 1) continue;
      var tag = child.localName;

      if (tag === 'TextObject') {
        var t = {
          id: parseInt(_attr(child, 'ID')) || 0,
          boundary: _parseF4(_attr(child, 'Boundary')) || [0, 0, 0, 0],
          size: parseFloat(_attr(child, 'Size')) || 3.175,
          ctm: _parseF6(_attr(child, 'CTM')),
          text: '',
          deltaX: [],
          textX: 0,
          textY: 0,
          fillColor: null,
          strokeColor: null,
          alpha: _attr(child, 'Alpha') ? parseInt(_attr(child, 'Alpha')) : null,
          weight: parseInt(_attr(child, 'Weight')) || 400,
          layerDrawParam: layerDpId
        };
        var tc = child.getElementsByTagNameNS('*', 'TextCode')[0];
        if (tc) {
          t.text = (tc.textContent || '').trim();
          t.textX = parseFloat(_attr(tc, 'X')) || 0;
          t.textY = parseFloat(_attr(tc, 'Y')) || 0;
          var dxAttr = _attr(tc, 'DeltaX');
          if (dxAttr) t.deltaX = _parseDeltaX(dxAttr);
        }
        var sc = child.getElementsByTagNameNS('*', 'StrokeColor')[0];
        if (sc) t.strokeColor = _parseColor(_attr(sc, 'Value'));
        var fc = child.getElementsByTagNameNS('*', 'FillColor')[0];
        if (fc) t.fillColor = _parseColor(_attr(fc, 'Value'));
        textObjs.push(t);
      } else if (tag === 'PathObject') {
        var p = {
          id: parseInt(_attr(child, 'ID')) || 0,
          boundary: _parseF4(_attr(child, 'Boundary')) || [0, 0, 0, 0],
          lineWidth: parseFloat(_attr(child, 'LineWidth')) || 0.25,
          strokeColor: null,
          fillColor: null,
          fill: _attr(child, 'Fill') === 'true',
          abbreviatedData: '',
          alpha: _attr(child, 'Alpha') ? parseInt(_attr(child, 'Alpha')) : null,
          layerDrawParam: layerDpId
        };
        var ad = child.getElementsByTagNameNS('*', 'AbbreviatedData')[0];
        if (ad) p.abbreviatedData = (ad.textContent || '').trim();
        var psc = child.getElementsByTagNameNS('*', 'StrokeColor')[0];
        if (psc) p.strokeColor = _parseColor(_attr(psc, 'Value'));
        var pfc = child.getElementsByTagNameNS('*', 'FillColor')[0];
        if (pfc) p.fillColor = _parseColor(_attr(pfc, 'Value'));
        pathObjs.push(p);
      } else if (tag === 'ImageObject') {
        var img = {
          id: parseInt(_attr(child, 'ID')) || 0,
          boundary: _parseF4(_attr(child, 'Boundary')) || [0, 0, 0, 0],
          resourceId: parseInt(_attr(child, 'ResourceID')) || 0,
          ctm: _parseF6(_attr(child, 'CTM')),
          alpha: _attr(child, 'Alpha') ? parseInt(_attr(child, 'Alpha')) : null,
          imageMask: _attr(child, 'ImageMask') ? parseInt(_attr(child, 'ImageMask')) : null
        };
        imgObjs.push(img);
      }
    }
  }

  return { texts: textObjs, paths: pathObjs, images: imgObjs };
}

function _parseDrawParams(xml) {
  var drawParams = {};
  var doc = parseXml(xml);
  var dpEls = doc.getElementsByTagNameNS('*', 'DrawParam');
  for (var di = 0; di < dpEls.length; di++) {
    var dpId = parseInt(_attr(dpEls[di], 'ID')) || 0;
    var dp = {
      id: dpId,
      relative: _attr(dpEls[di], 'Relative') ? parseInt(_attr(dpEls[di], 'Relative')) : null,
      lineWidth: parseFloat(_attr(dpEls[di], 'LineWidth')) || 0.25,
      strokeColor: null,
      fillColor: null
    };
    var dpSc = dpEls[di].getElementsByTagNameNS('*', 'StrokeColor');
    if (dpSc.length > 0) dp.strokeColor = _parseColor(_attr(dpSc[0], 'Value'));
    var dpFc = dpEls[di].getElementsByTagNameNS('*', 'FillColor');
    if (dpFc.length > 0) dp.fillColor = _parseColor(_attr(dpFc[0], 'Value'));
    drawParams[dpId] = dp;
  }

  return drawParams;
}

function _resolveDrawParam(drawParams, paramId) {
  var lw = 0.25;
  var stroke = null;
  var fill = null;
  var visited = {};
  var currentId = paramId;
  while (currentId && !visited[currentId]) {
    visited[currentId] = true;
    var dp = drawParams[currentId];
    if (!dp) break;
    if (dp.lineWidth > 0) lw = dp.lineWidth;
    if (!stroke && dp.strokeColor) stroke = dp.strokeColor;
    if (!fill && dp.fillColor) fill = dp.fillColor;
    currentId = dp.relative;
  }
  return { lineWidth: lw, strokeColor: stroke, fillColor: fill };
}

function _applyDrawParamDefaults(paths, texts, drawParams) {
  var cache = {};
  for (var pi = 0; pi < paths.length; pi++) {
    var p = paths[pi];
    if (p.layerDrawParam != null) {
      if (!cache[p.layerDrawParam]) cache[p.layerDrawParam] = _resolveDrawParam(drawParams, p.layerDrawParam);
      var dp = cache[p.layerDrawParam];
      if (!p.strokeColor) p.strokeColor = dp.strokeColor;
      if (!p.fillColor) p.fillColor = dp.fillColor;
      if (p.lineWidth === 0) p.lineWidth = dp.lineWidth;
    }
  }
  for (var ti = 0; ti < texts.length; ti++) {
    var t = texts[ti];
    if (t.layerDrawParam != null) {
      if (!cache[t.layerDrawParam]) cache[t.layerDrawParam] = _resolveDrawParam(drawParams, t.layerDrawParam);
      var dp2 = cache[t.layerDrawParam];
      if (!t.fillColor) t.fillColor = dp2.fillColor;
      if (!t.strokeColor) t.strokeColor = dp2.strokeColor;
    }
  }
}

function _parseImageResources(xml) {
  var images = {};
  var doc = parseXml(xml);
  var mmEls = doc.getElementsByTagNameNS('*', 'MultiMedia');
  for (var i = 0; i < mmEls.length; i++) {
    var id = parseInt(_attr(mmEls[i], 'ID'));
    var mf = mmEls[i].getElementsByTagNameNS('*', 'MediaFile')[0];
    if (mf && !isNaN(id)) {
      images[id] = (mf.textContent || '').trim();
    }
  }
  return images;
}

function _parseAnnotations(xml) {
  var allTexts = [];
  var allImgs = [];
  var doc = parseXml(xml);
  var annots = doc.getElementsByTagNameNS('*', 'Annot');

  for (var ai = 0; ai < annots.length; ai++) {
    var annot = annots[ai];
    var appearances = annot.getElementsByTagNameNS('*', 'Appearance');
    for (var apIdx = 0; apIdx < appearances.length; apIdx++) {
      var ap = appearances[apIdx];
      var apBoundary = _parseF4(_attr(ap, 'Boundary'));
      var offsetX = apBoundary ? apBoundary[0] : 0;
      var offsetY = apBoundary ? apBoundary[1] : 0;

      // Same as Rust: ensure Content>Layer wrapper exists before parsing.
      // Standard OFD Appearance already has <Content><Layer>, but non-standard
      // files may place TextObject/ImageObject directly inside Appearance.
      var apXml = new XMLSerializer().serializeToString(ap);
      var apDoc = parseXml(apXml);
      var layers = apDoc.getElementsByTagNameNS('*', 'Layer');
      var content;
      if (layers.length > 0) {
        content = _parseOfdContent(apXml);
      } else {
        // Wrap in Content>Layer so _parseOfdContent can find objects
        var innerXml = _stripXmlNs(apXml).replace(/<\?[^?]*\?>/g, '');
        content = _parseOfdContent('<Content><Layer>' + innerXml + '</Layer></Content>');
      }
      for (var ci = 0; ci < content.texts.length; ci++) {
        var t = content.texts[ci];
        t.boundary[0] += offsetX;
        t.boundary[1] += offsetY;
        allTexts.push(t);
      }
      for (var ii = 0; ii < content.images.length; ii++) {
        var img = content.images[ii];
        img.boundary[0] += offsetX;
        img.boundary[1] += offsetY;
        allImgs.push(img);
      }
    }
  }

  return { texts: allTexts, images: allImgs };
}

// =====================================================
// 页面图层合成
// =====================================================

function _buildOfdSvg(pageW, pageH, tplTexts, tplPaths, tplImgs, pageTexts, pagePaths, pageImgs, annotTexts, annotImgs, imageData) {
  var s = OFD_SVG_SCALE;
  var vw = pageW * s;
  var vh = pageH * s;

  var svg = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 ' + vw.toFixed(1) + ' ' + vh.toFixed(1) + '" width="' + vw.toFixed(1) + '" height="' + vh.toFixed(1) + '" style="background:white">';

  svg += '<g id="template">';
  for (var i = 0; i < tplPaths.length; i++) svg += _buildSvgPath(tplPaths[i], s);
  for (var i = 0; i < tplTexts.length; i++) svg += _buildSvgText(tplTexts[i], s, s);
  for (var i = 0; i < tplImgs.length; i++) svg += _buildSvgImage(tplImgs[i], imageData, s);
  svg += '</g>';

  svg += '<g id="content">';
  for (var i = 0; i < pagePaths.length; i++) svg += _buildSvgPath(pagePaths[i], s);
  for (var i = 0; i < pageTexts.length; i++) svg += _buildSvgText(pageTexts[i], s, s);
  for (var i = 0; i < pageImgs.length; i++) svg += _buildSvgImage(pageImgs[i], imageData, s);
  svg += '</g>';

  svg += '<g id="annotations">';
  for (var i = 0; i < annotTexts.length; i++) svg += _buildSvgText(annotTexts[i], s, s);
  for (var i = 0; i < annotImgs.length; i++) svg += _buildSvgImage(annotImgs[i], imageData, s);
  svg += '</g>';

  svg += '</svg>';
  return svg;
}

// =====================================================
// Main entry: parse OFD from ArrayBuffer
// =====================================================

export async function readOfd(zip, signal) {
  var expandedSize = 0;
  for (const entry of Object.values(zip.files)) {
    expandedSize += entry._data?.uncompressedSize ?? 0;
  }
  if (expandedSize > 200 * 1024 * 1024) throw new Error('OFD 解包后超过 200 MB');

  async function zipReadStr(name) {
    signal.throwIfAborted();
    var f = zip.file(name);
    if (!f) return null;
    return await f.async('string');
  }

  async function zipReadBytes(name) {
    signal.throwIfAborted();
    var f = zip.file(name);
    if (!f) return null;
    return await f.async('uint8array');
  }

  // 1. Read OFD.xml
  var ofdXml = await zipReadStr('OFD.xml');
  if (!ofdXml) throw new Error('OFD.xml 不存在');

  // 2. Find DocRoot (usually "Doc_0/Document.xml")
  var docRoot = 'Doc_0/Document.xml';
  var ofdDoc = parseXml(ofdXml);
  var docRootEls = ofdDoc.getElementsByTagNameNS('*', 'DocRoot');
  if (docRootEls.length > 0 && docRootEls[0].textContent) {
    docRoot = docRootEls[0].textContent.trim().replace(/^\//, '');
  }

  var baseDir = docRoot.includes('/') ? docRoot.slice(0, docRoot.lastIndexOf('/') + 1) : '';
  const resolvePart = name => name.startsWith('/') ? name.slice(1) : baseDir + name;

  // 4. Read Document.xml
  var docXml = await zipReadStr(docRoot);
  if (!docXml) throw new Error(docRoot + ' 不存在');

  var docDom = parseXml(docXml);

  const templateEntries = [...docDom.getElementsByTagNameNS('*', 'TemplatePage')];
  if (!templateEntries.length) templateEntries.push(...docDom.getElementsByTagNameNS('*', 'Template'));
  const pagePaths = [...docDom.getElementsByTagNameNS('*', 'Page')]
    .map(node => _attr(node, 'BaseLoc')).filter(Boolean).map(resolvePart);

  // 公共资源中的模板画笔。
  var publicResXml = await zipReadStr(resolvePart('PublicRes.xml'));
  var drawParams = publicResXml ? _parseDrawParams(publicResXml) : {};

  // 6. Parse DocumentRes.xml for image resources
  var docResXml = await zipReadStr(resolvePart('DocumentRes.xml'));
  var imageResources = docResXml ? _parseImageResources(docResXml) : {};

  // Load image data as base64 data URLs
  // OFD spec: image file paths in DocumentRes.xml are relative to baseDir/Res/
  var imageData = {};
  var imageRawBytes = {};
  var imageFileNames = {};
  var imageEntries = Object.keys(imageResources);
  for (var ii = 0; ii < imageEntries.length; ii++) {
    var imgId = imageEntries[ii];
    var imgPath = baseDir + 'Res/' + imageResources[imgId];
    var imgBytes = await zipReadBytes(imgPath);
    if (imgBytes) {
      imageRawBytes[imgId] = imgBytes;
      imageFileNames[imgId] = imageResources[imgId];
    }
  }

  // Also scan per-page resources
  for (var ppi = 0; ppi < pagePaths.length; ppi++) {
    var pageXml = await zipReadStr(pagePaths[ppi]);
    if (!pageXml) continue;
    var pageDom = parseXml(pageXml);
    var resEls = pageDom.getElementsByTagNameNS('*', 'Resource');
    for (var ri = 0; ri < resEls.length; ri++) {
      var resBaseLoc = _attr(resEls[ri], 'BaseLoc');
      if (!resBaseLoc) continue;
      var resXml = await zipReadStr(resolvePart(resBaseLoc));
      if (!resXml) continue;
      var pageImgRes = _parseImageResources(resXml);
      var pageImgKeys = Object.keys(pageImgRes);
      for (var ki = 0; ki < pageImgKeys.length; ki++) {
        var pid = pageImgKeys[ki];
        if (imageRawBytes[pid]) continue;
        var pImgPath = baseDir + 'Res/' + pageImgRes[pid];
        var pImgBytes = await zipReadBytes(pImgPath);
        if (pImgBytes) {
          imageRawBytes[pid] = pImgBytes;
          imageFileNames[pid] = pageImgRes[pid];
        }
      }
    }
  }

  const templates = new Map();
  for (const entry of templateEntries) {
    const location = _attr(entry, 'BaseLoc');
    const xml = location && await zipReadStr(resolvePart(location));
    if (!xml) continue;
    const template = _parseOfdContent(xml);
    _applyDrawParamDefaults(template.paths, template.texts, drawParams);
    templates.set(_attr(entry, 'ID'), template);
  }
  const empty = { texts: [], paths: [], images: [] };

  if (!pagePaths.length) throw new Error('OFD 缺少页面');
  var pages = [];
  var defaultBox = _parseF4(docDom.getElementsByTagNameNS('*', 'PhysicalBox')[0]?.textContent);
  for (var index = 0; index < pagePaths.length; index++) {
    var contentXml = await zipReadStr(pagePaths[index]);
    if (!contentXml) throw new Error('OFD 页面缺少内容');
    var page = _parseOfdContent(contentXml);
    const pageDom = parseXml(contentXml);
    const templateRef = pageDom.getElementsByTagNameNS('*', 'Template')[0];
    const templateId = _attr(templateRef, 'TemplateID');
    page.template = (templateId ? templates.get(templateId)
      : templateEntries.length === 1 ? templates.values().next().value : undefined) || empty;
    page.box = _parseF4(pageDom.getElementsByTagNameNS('*', 'PhysicalBox')[0]?.textContent) || defaultBox;
    var annotXml = await zipReadStr(baseDir + 'Annots/Page_' + index + '/Annotation.xml');
    page.annotations = annotXml ? _parseAnnotations(annotXml) : { texts: [], images: [] };
    pages.push(page);
  }

  // 6b. Generate image data URLs (applying ImageMask compositing where needed)
  var maskMap = {};
  function collectMasks(imgs) {
    for (var mi = 0; mi < imgs.length; mi++) {
      if (imgs[mi].imageMask != null) {
        maskMap[imgs[mi].resourceId] = imgs[mi].imageMask;
      }
    }
  }
  for (const template of templates.values()) collectMasks(template.images);
  for (const page of pages) {
    collectMasks(page.images);
    collectMasks(page.annotations.images);
  }

  var imageRawKeys = Object.keys(imageRawBytes);
  for (var ik = 0; ik < imageRawKeys.length; ik++) {
    var resId = imageRawKeys[ik];
    var bytes = imageRawBytes[resId];
    var fName = imageFileNames[resId] || '';
    var mime = fName.toLowerCase().endsWith('.png') || fName.toLowerCase().endsWith('.bmp')
      ? 'image/png' : 'image/jpeg';

    // Check if this image has a mask
    if (maskMap[resId] && imageRawBytes[maskMap[resId]]) {
      // Try canvas compositing for ImageMask
      try {
        var mainImg = await _loadImageFromBytes(bytes, mime);
        var maskBytes = imageRawBytes[maskMap[resId]];
        var maskMime = 'image/jpeg'; // masks are usually JPEG
        var maskImg = await _loadImageFromBytes(maskBytes, maskMime);
        if (mainImg.width === maskImg.width && mainImg.height === maskImg.height) {
          var compCanvas = document.createElement('canvas');
          compCanvas.width = mainImg.width;
          compCanvas.height = mainImg.height;
          var compCtx = compCanvas.getContext('2d');
          compCtx.drawImage(mainImg, 0, 0);
          var mainData = compCtx.getImageData(0, 0, compCanvas.width, compCanvas.height);
          var maskCanvas = document.createElement('canvas');
          maskCanvas.width = maskImg.width;
          maskCanvas.height = maskImg.height;
          var maskCtx = maskCanvas.getContext('2d');
          maskCtx.drawImage(maskImg, 0, 0);
          var maskData = maskCtx.getImageData(0, 0, maskCanvas.width, maskCanvas.height);
          for (var px = 0; px < mainData.data.length; px += 4) {
            mainData.data[px + 3] = maskData.data[px]; // Use red channel as alpha
          }
          compCtx.putImageData(mainData, 0, 0);
          imageData[resId] = compCanvas.toDataURL('image/png');
          continue;
        }
      } catch (e) {
        // 合成失败时沿用原图。
      }
    }

    // Default: encode as-is
    var b64 = '';
    for (var bi = 0; bi < bytes.length; bi++) b64 += String.fromCharCode(bytes[bi]);
    imageData[resId] = 'data:' + mime + ';base64,' + btoa(b64);
  }

  return pages.map(page => {
    var [, , widthMm, heightMm] = page.box || [0, 0, 210, 140];
    if (![widthMm, heightMm].every(value => Number.isFinite(value) && value > 0)) {
      throw new Error('OFD 页面尺寸无效');
    }
    return {
      widthMm,
      heightMm,
      svg: _buildOfdSvg(widthMm, heightMm, page.template.texts, page.template.paths, page.template.images,
        page.texts, page.paths, page.images, page.annotations.texts, page.annotations.images, imageData),
    };
  });
}

// Helper: load image bytes into an HTML Image element
function _loadImageFromBytes(bytes, mime) {
  return new Promise(function(resolve, reject) {
    var b64 = '';
    for (var i = 0; i < bytes.length; i++) b64 += String.fromCharCode(bytes[i]);
    var dataUrl = 'data:' + mime + ';base64,' + btoa(b64);
    var img = new Image();
    img.onload = function() { resolve(img); };
    img.onerror = function() { reject(new Error('Image load failed')); };
    img.src = dataUrl;
  });
}
