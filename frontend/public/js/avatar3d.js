/**
 * Amy 3D Animated Avatar (Three.js TalkingHead / Stylized Cyber-Anime Character)
 * Features:
 * - Real-time audio amplitude lip-sync (jaw/mouth blendshape scaling)
 * - Natural eye blinking, saccades, and mouse look-at tracking
 * - Idle breathing, floating hair/head-bob, and holographic aura rings
 * - Mood state lighting & expressions (happy, focused, excited)
 */
class AmyAvatar3D {
  constructor(canvasId) {
    this.canvas = document.getElementById(canvasId);
    this.mood = "happy";
    this.speakingVolume = 0; // 0.0 to 1.0 driven by WebAudio Analyser
    this.isListening = false;
    this.mouseX = 0;
    this.mouseY = 0;
    this.blinkTimer = 0;
    this.isBlinking = false;

    this.initScene();
    this.buildCharacter();
    this.bindEvents();
    this.animate();
  }

  initScene() {
    const width = this.canvas.clientWidth || 420;
    const height = this.canvas.clientHeight || 330;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(36, width / height, 0.1, 100);
    this.camera.position.set(0, 0.25, 4.3);

    this.renderer = new THREE.WebGLRenderer({
      canvas: this.canvas,
      antialias: true,
      alpha: true
    });
    this.renderer.setSize(width, height);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

    // Lighting
    const ambient = new THREE.AmbientLight(0xffffff, 0.78);
    this.scene.add(ambient);

    this.keyLight = new THREE.DirectionalLight(0xffe4f0, 1.15);
    this.keyLight.position.set(2.5, 3.5, 4.0);
    this.scene.add(this.keyLight);

    this.rimLight = new THREE.PointLight(0xff6b9d, 1.8, 10);
    this.rimLight.position.set(-2.2, 1.5, -1.5);
    this.scene.add(this.rimLight);

    this.fillLight = new THREE.PointLight(0x6366f1, 1.1, 8);
    this.fillLight.position.set(2.2, -1.2, 2.0);
    this.scene.add(this.fillLight);
  }

  buildCharacter() {
    this.rootGroup = new THREE.Group();
    this.scene.add(this.rootGroup);

    // Body / Shoulders
    const torsoGeo = new THREE.CylinderGeometry(0.42, 0.65, 1.1, 24);
    const torsoMat = new THREE.MeshStandardMaterial({
      color: 0x1e2235,
      roughness: 0.4,
      metalness: 0.3
    });
    this.torso = new THREE.Mesh(torsoGeo, torsoMat);
    this.torso.position.set(0, -1.05, 0);
    this.rootGroup.add(this.torso);

    // Glowing Cyber Collar / Core
    const collarGeo = new THREE.TorusGeometry(0.43, 0.035, 12, 48);
    this.collarMat = new THREE.MeshBasicMaterial({ color: 0xff6b9d });
    const collar = new THREE.Mesh(collarGeo, this.collarMat);
    collar.rotation.x = Math.PI / 2;
    collar.position.set(0, -0.55, 0);
    this.rootGroup.add(collar);

    // Neck
    const neckGeo = new THREE.CylinderGeometry(0.18, 0.21, 0.4, 20);
    const skinMat = new THREE.MeshStandardMaterial({
      color: 0xffdfd4,
      roughness: 0.55,
      metalness: 0.05
    });
    const neck = new THREE.Mesh(neckGeo, skinMat);
    neck.position.set(0, -0.35, 0);
    this.rootGroup.add(neck);

    // Head Group
    this.headGroup = new THREE.Group();
    this.headGroup.position.set(0, 0.28, 0);
    this.rootGroup.add(this.headGroup);

    // Head Base (Stylized Anime/Pixar Proportions)
    const headGeo = new THREE.SphereGeometry(0.68, 36, 36);
    headGeo.scale(0.95, 1.06, 0.92);
    const headMesh = new THREE.Mesh(headGeo, skinMat);
    this.headGroup.add(headMesh);

    // Blush Cheeks
    const blushGeo = new THREE.CircleGeometry(0.11, 20);
    const blushMat = new THREE.MeshBasicMaterial({
      color: 0xff7da7,
      transparent: true,
      opacity: 0.38
    });
    const leftBlush = new THREE.Mesh(blushGeo, blushMat);
    leftBlush.position.set(-0.34, -0.06, 0.56);
    leftBlush.rotation.y = -0.35;
    const rightBlush = new THREE.Mesh(blushGeo, blushMat);
    rightBlush.position.set(0.34, -0.06, 0.56);
    rightBlush.rotation.y = 0.35;
    this.headGroup.add(leftBlush, rightBlush);

    // Eyes Group
    const eyeWhiteGeo = new THREE.SphereGeometry(0.135, 24, 24);
    eyeWhiteGeo.scale(1.0, 1.15, 0.4);
    const eyeWhiteMat = new THREE.MeshBasicMaterial({ color: 0xffffff });

    const irisGeo = new THREE.SphereGeometry(0.088, 24, 24);
    irisGeo.scale(1.0, 1.15, 0.45);
    this.irisMat = new THREE.MeshBasicMaterial({ color: 0x6366f1 });

    const pupilGeo = new THREE.SphereGeometry(0.048, 16, 16);
    pupilGeo.scale(1.0, 1.1, 0.5);
    const pupilMat = new THREE.MeshBasicMaterial({ color: 0x0f172a });

    const glintGeo = new THREE.CircleGeometry(0.026, 12);
    const glintMat = new THREE.MeshBasicMaterial({ color: 0xffffff });

    const makeEye = (xSign) => {
      const g = new THREE.Group();
      g.position.set(xSign * 0.24, 0.08, 0.56);
      const white = new THREE.Mesh(eyeWhiteGeo, eyeWhiteMat);
      const iris = new THREE.Mesh(irisGeo, this.irisMat);
      iris.position.z = 0.025;
      const pupil = new THREE.Mesh(pupilGeo, pupilMat);
      pupil.position.z = 0.042;
      const glint = new THREE.Mesh(glintGeo, glintMat);
      glint.position.set(0.03, 0.04, 0.068);
      g.add(white, iris, pupil, glint);
      return { group: g, iris, pupil };
    };

    this.leftEye = makeEye(-1);
    this.rightEye = makeEye(1);
    this.headGroup.add(this.leftEye.group, this.rightEye.group);

    // Eyebrows
    const browGeo = new THREE.BoxGeometry(0.22, 0.032, 0.04);
    const hairMat = new THREE.MeshStandardMaterial({
      color: 0xff6b9d,
      roughness: 0.35,
      metalness: 0.15
    });
    this.leftBrow = new THREE.Mesh(browGeo, hairMat);
    this.leftBrow.position.set(-0.24, 0.28, 0.58);
    this.leftBrow.rotation.z = 0.08;

    this.rightBrow = new THREE.Mesh(browGeo, hairMat);
    this.rightBrow.position.set(0.24, 0.28, 0.58);
    this.rightBrow.rotation.z = -0.08;
    this.headGroup.add(this.leftBrow, this.rightBrow);

    // Mouth (Dynamic Lip-Sync Mesh)
    const mouthGeo = new THREE.SphereGeometry(0.11, 24, 24);
    mouthGeo.scale(1.1, 0.32, 0.3);
    const mouthMat = new THREE.MeshBasicMaterial({ color: 0xd946ef });
    this.mouth = new THREE.Mesh(mouthGeo, mouthMat);
    this.mouth.position.set(0, -0.22, 0.59);
    this.headGroup.add(this.mouth);

    // Inner mouth cavity for open-mouth vowel depth
    const innerMouthGeo = new THREE.SphereGeometry(0.095, 20, 20);
    innerMouthGeo.scale(1.0, 0.28, 0.25);
    const innerMouthMat = new THREE.MeshBasicMaterial({ color: 0x701a45 });
    this.innerMouth = new THREE.Mesh(innerMouthGeo, innerMouthMat);
    this.innerMouth.position.set(0, -0.22, 0.605);
    this.headGroup.add(this.innerMouth);

    // Stylized Hair Cap & Bangs
    const hairCapGeo = new THREE.SphereGeometry(0.73, 32, 32, 0, Math.PI * 2, 0, Math.PI * 0.65);
    const hairCap = new THREE.Mesh(hairCapGeo, hairMat);
    hairCap.position.set(0, 0.06, -0.03);
    this.headGroup.add(hairCap);

    // Side Hair Locks
    const lockGeo = new THREE.ConeGeometry(0.22, 0.95, 16);
    const leftLock = new THREE.Mesh(lockGeo, hairMat);
    leftLock.position.set(-0.58, -0.15, 0.15);
    leftLock.rotation.z = 0.22;
    leftLock.rotation.x = 0.15;

    const rightLock = new THREE.Mesh(lockGeo, hairMat);
    rightLock.position.set(0.58, -0.15, 0.15);
    rightLock.rotation.z = -0.22;
    rightLock.rotation.x = 0.15;
    this.headGroup.add(leftLock, rightLock);

    // Front Bangs
    const bangGeo = new THREE.ConeGeometry(0.16, 0.45, 12);
    for (let i = -2; i <= 2; i++) {
      const bang = new THREE.Mesh(bangGeo, hairMat);
      bang.position.set(i * 0.16, 0.48, 0.52 - Math.abs(i) * 0.04);
      bang.rotation.x = 0.35;
      bang.rotation.z = -i * 0.1;
      this.headGroup.add(bang);
    }

    // Cyber Headphones / Neural Halo
    const haloGeo = new THREE.TorusGeometry(0.76, 0.025, 16, 64);
    this.haloMat = new THREE.MeshBasicMaterial({
      color: 0x38bdf8,
      transparent: true,
      opacity: 0.75
    });
    this.halo = new THREE.Mesh(haloGeo, this.haloMat);
    this.halo.rotation.x = Math.PI / 2.3;
    this.halo.position.set(0, 0.72, -0.1);
    this.headGroup.add(this.halo);

    // Ear Cups
    const earGeo = new THREE.CylinderGeometry(0.18, 0.18, 0.12, 24);
    const earMat = new THREE.MeshStandardMaterial({ color: 0x1e293b, metalness: 0.8, roughness: 0.2 });
    const leftEar = new THREE.Mesh(earGeo, earMat);
    leftEar.rotation.z = Math.PI / 2;
    leftEar.position.set(-0.68, 0.04, 0.05);
    const rightEar = leftEar.clone();
    rightEar.position.set(0.68, 0.04, 0.05);
    this.headGroup.add(leftEar, rightEar);
  }

  setMood(mood) {
    this.mood = mood;
    if (mood === "happy") {
      this.irisMat.color.setHex(0x6366f1);
      this.haloMat.color.setHex(0x38bdf8);
      this.collarMat.color.setHex(0xff6b9d);
      this.leftBrow.rotation.z = 0.08;
      this.rightBrow.rotation.z = -0.08;
    } else if (mood === "focused") {
      this.irisMat.color.setHex(0x10b981);
      this.haloMat.color.setHex(0x6366f1);
      this.collarMat.color.setHex(0x6366f1);
      this.leftBrow.rotation.z = -0.14;
      this.rightBrow.rotation.z = 0.14;
    } else if (mood === "excited") {
      this.irisMat.color.setHex(0xf43f5e);
      this.haloMat.color.setHex(0xf59e0b);
      this.collarMat.color.setHex(0xf59e0b);
      this.leftBrow.rotation.z = 0.2;
      this.rightBrow.rotation.z = -0.2;
    }
  }

  setSpeakingVolume(vol) {
    // Smoothly clamp 0.0 to 1.0
    this.speakingVolume = Math.max(0, Math.min(1.0, vol));
  }

  bindEvents() {
    const resize = () => {
      if (!this.canvas) return;
      const w = this.canvas.parentElement.clientWidth;
      const h = this.canvas.parentElement.clientHeight;
      if (!w || !h) return;
      this.camera.aspect = w / h;
      // Keep the whole head + shoulders in frame on narrow / short containers
      this.camera.position.z = w / h < 1 ? 4.3 / Math.max(0.62, w / h) * 0.9 : 4.3;
      this.camera.updateProjectionMatrix();
      this.renderer.setSize(w, h, false);
    };
    window.addEventListener("resize", resize);
    if (window.ResizeObserver) new ResizeObserver(resize).observe(this.canvas.parentElement);
    resize();

    window.addEventListener("mousemove", (e) => {
      const rect = this.canvas.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      this.mouseX = Math.max(-1, Math.min(1, (e.clientX - cx) / 350));
      this.mouseY = Math.max(-1, Math.min(1, (e.clientY - cy) / 350));
    });
  }

  animate() {
    requestAnimationFrame(() => this.animate());

    const t = performance.now() * 0.001;

    // 1. Subtle Idle Breathing & Floating
    this.rootGroup.position.y = Math.sin(t * 2.1) * 0.035;
    this.halo.rotation.z = t * 0.6;

    // 2. Head Look-At + Speaking Nod
    const speakNod = this.speakingVolume > 0.05 ? Math.sin(t * 14) * this.speakingVolume * 0.06 : 0;
    const targetRotY = this.mouseX * 0.28 + Math.sin(t * 0.9) * 0.05;
    const targetRotX = this.mouseY * 0.18 + Math.cos(t * 1.2) * 0.03 + speakNod;

    this.headGroup.rotation.y += (targetRotY - this.headGroup.rotation.y) * 0.08;
    this.headGroup.rotation.x += (targetRotX - this.headGroup.rotation.x) * 0.08;

    // 3. Natural Blinking
    this.blinkTimer += 0.016;
    if (this.blinkTimer > 3.6 && !this.isBlinking) {
      this.isBlinking = true;
      setTimeout(() => {
        this.isBlinking = false;
        this.blinkTimer = Math.random() * 1.2;
      }, 130);
    }
    const eyeScaleY = this.isBlinking ? 0.08 : 1.0;
    this.leftEye.group.scale.y += (eyeScaleY - this.leftEye.group.scale.y) * 0.4;
    this.rightEye.group.scale.y += (eyeScaleY - this.rightEye.group.scale.y) * 0.4;

    // 4. Lip-Sync Mouth Blendshapes
    const openY = 0.28 + this.speakingVolume * 1.85;
    const openX = 1.05 - this.speakingVolume * 0.25 + (this.mood === "happy" ? 0.12 : 0);
    this.mouth.scale.set(openX, openY, 0.35);
    this.innerMouth.scale.set(openX * 0.88, openY * 0.92, 0.3);

    this.renderer.render(this.scene, this.camera);
  }
}

window.AmyAvatar3D = AmyAvatar3D;
