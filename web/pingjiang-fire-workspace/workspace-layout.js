(() => {
    'use strict';

    const body = document.body;
    const view = body.dataset.view;
    const get = id => document.getElementById(id);
    const pages = [
        ['graph', 'graph.html', '纯图结构'],
        ['simulation', 'simulation.html', '火灾蔓延模拟'],
        ['routes', 'routes.html', '最短救援路径'],
    ];
    const incoming = new URLSearchParams(location.search);
    const oldHeader = body.querySelector('header');
    const oldMain = body.querySelector('main');
    const header = document.createElement('header');
    const title = document.createElement('h1');
    const navigation = document.createElement('nav');
    const actions = document.createElement('div');
    header.className = 'workspace-header';
    navigation.className = 'workspace-nav';
    navigation.setAttribute('aria-label', '平江消防演示页面');
    actions.className = 'workspace-actions';
    title.textContent = '平江片区消防演示';
    if (view === 'routes') {
        actions.append(get('route-download'));
        document.title = '平江 · 最短救援路径';
    } else {
        get('page-title').hidden = true;
        header.append(get('page-title'));
        const download = document.createElement('a');
        download.href = view === 'graph' ? 'fire-facilities.html' : 'decay-summary.csv';
        download.textContent = view === 'graph' ? '消防设施地图' : '逐情景 CSV';
        actions.append(download);
    }

    function destination(page, href) {
        const parameters = new URLSearchParams();
        const building = view === 'routes' ? get('building').dataset.selected
            : get(view === 'graph' ? 'node-select' : 'selected').value;
        if (building) parameters.set(page === 'routes' ? 'building' : 'target', building);
        for (const key of ['layout', 'seed', 'material', 'profile']) {
            const value = get(key)?.value || incoming.get(key);
            if (value) parameters.set(key, value);
        }
        return parameters.size ? href + '?' + parameters : href;
    }

    for (const [page, href, label] of pages) {
        const link = document.createElement('a');
        link.href = href;
        link.textContent = label;
        if (page === view) link.setAttribute('aria-current', 'page');
        const setDestination = () => { link.href = destination(page, href); };
        for (const event of ['pointerdown', 'focus', 'click', 'contextmenu']) {
            link.addEventListener(event, setDestination);
        }
        navigation.append(link);
    }
    header.append(title, navigation, actions);
    body.insertBefore(header, body.firstChild);

    const layout = view === 'routes' ? oldMain : document.createElement('main');
    layout.classList.add('workspace-layout');
    if (view === 'routes') {
        oldHeader.remove();
        const board = oldMain.querySelector('.map');
        board.classList.add('workspace-board');
        board.querySelector('.controls').classList.add('workspace-zoom');
        board.querySelector('.legend').classList.add('workspace-legend');
        const sidebar = oldMain.querySelector('aside');
        sidebar.classList.add('workspace-sidebar');
        sidebar.setAttribute('aria-label', '消防路径控制与建筑详情');
    } else {
        const controls = document.createElement('div');
        controls.className = 'workspace-controls';
        const note = oldHeader.querySelector('.hint');
        if (view === 'graph') {
            const board = oldMain.querySelector('.board');
            const sidebar = oldMain.querySelector('.inspector');
            const [find, zoom] = board.querySelectorAll('.board-bar .view-tools');
            zoom.classList.add('workspace-zoom');
            zoom.prepend(get('zoom-in'));
            get('fit').textContent = '全图';
            const legend = board.querySelector('.legend');
            legend.classList.add('workspace-legend');
            const directions = get('direction-key');
            directions.classList.add('hint');
            controls.append(oldMain.querySelector('.toolbar'), find, get('timeline'), note, directions, get('time-note'));
            sidebar.prepend(controls);
            sidebar.append(get('facilities'), oldMain.querySelector(':scope > p.hint'));
            board.append(zoom);
            board.querySelector('.board-bar').remove();
            board.classList.add('workspace-board');
            sidebar.classList.add('workspace-sidebar');
            layout.append(board, sidebar);
        } else {
            const board = oldMain.querySelector('.grid > section');
            const sidebar = document.createElement('aside');
            sidebar.setAttribute('aria-label', '蔓延模拟控制与建筑详情');
            const [legend, boundaries, mapOptions] = board.querySelectorAll('.legend');
            legend.classList.add('workspace-legend');
            legend.append(boundaries);
            const caption = board.querySelector('.caption');
            caption.querySelector('h2').hidden = true;
            const timeControls = oldMain.querySelector('.timeline');
            const timingNote = oldMain.querySelector(':scope > p.hint');
            controls.append(oldMain.querySelector('.toolbar'), timeControls, mapOptions, note, timingNote, caption);
            sidebar.append(controls, oldMain.querySelector('.side'), oldMain.querySelector('footer'));
            // Keep the drill-through link that the simulation updates with the current case.
            const links = document.createElement('div');
            links.className = 'workspace-detail-links';
            links.append(get('graph-link'), get('facilities-link'));
            sidebar.append(links);
            board.classList.add('workspace-board');
            sidebar.classList.add('workspace-sidebar');
            layout.append(board, sidebar);
            document.addEventListener('DOMContentLoaded', () => initializeSimulationMap(board), {once: true});
        }
        oldMain.replaceWith(layout);
    }

    function initializeSimulationMap(board) {
        const map = get('map');
        const initialCamera = map.getAttribute('viewBox').split(/\s+/).map(Number);
        let camera = initialCamera.slice();
        let drag = null;
        let suppressClick = false;
        const tools = document.createElement('div');
        tools.className = 'view-tools workspace-zoom';
        board.append(tools);

        const setCamera = next => {
            camera = next;
            map.setAttribute('viewBox', camera.join(' '));
        };
        const zoom = (factor, point) => {
            const [x, y, width, height] = camera;
            const nextWidth = Math.max(initialCamera[2] / 8, Math.min(initialCamera[2] * 2, width * factor));
            const ratio = nextWidth / width;
            setCamera([point.x + (x - point.x) * ratio, point.y + (y - point.y) * ratio,
                nextWidth, height * ratio]);
        };
        const cameraCenter = () => ({x: camera[0] + camera[2] / 2, y: camera[1] + camera[3] / 2});
        for (const [label, name, action] of [
            ['＋', '放大', () => zoom(.77, cameraCenter())],
            ['−', '缩小', () => zoom(1.3, cameraCenter())],
            ['全图', '全图', () => setCamera(initialCamera.slice())],
        ]) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.setAttribute('aria-label', name);
            button.onclick = action;
            tools.append(button);
        }
        const mapPoint = event => new DOMPoint(event.clientX, event.clientY).matrixTransform(map.getScreenCTM().inverse());
        map.addEventListener('wheel', event => {
            event.preventDefault();
            zoom(event.deltaY < 0 ? .86 : 1.16, mapPoint(event));
        }, {passive: false});
        map.addEventListener('pointerdown', event => {
            if (!event.isPrimary || event.button !== 0) return;
            suppressClick = false;
            drag = {id: event.pointerId, x: event.clientX, y: event.clientY, anchor: mapPoint(event)};
        });
        map.addEventListener('pointermove', event => {
            if (drag?.id !== event.pointerId) return;
            if (!suppressClick && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return;
            if (!suppressClick) map.setPointerCapture(event.pointerId);
            suppressClick = true;
            const point = mapPoint(event);
            setCamera([camera[0] + drag.anchor.x - point.x, camera[1] + drag.anchor.y - point.y,
                camera[2], camera[3]]);
        });
        for (const event of ['pointerup', 'pointercancel', 'lostpointercapture']) {
            map.addEventListener(event, () => { drag = null; });
        }
        map.addEventListener('click', event => {
            if (!suppressClick) return;
            suppressClick = false;
            event.stopImmediatePropagation();
        }, true);

    }
})();
