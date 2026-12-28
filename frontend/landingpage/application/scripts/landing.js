window.addEventListener("load", function () {

    const imagen = document.querySelector(".imagen-proposito");

    if (imagen) {
        imagen.classList.add("mostrar");
    }

});

document.addEventListener("DOMContentLoaded", () => {

    const elementos = document.querySelectorAll(".animar");

    const observer = new IntersectionObserver((entries) => {

        entries.forEach(entry => {

            if (entry.isIntersecting) {
                entry.target.classList.add("visible");
            }

        });

    }, {
        threshold: 0.15
    });

    elementos.forEach(el => {
        observer.observe(el);
    });

});

window.addEventListener("load", () => {

    const imgFunciones = document.querySelector(".imagen-funciones");

    if (imgFunciones) {
        imgFunciones.classList.add("mostrar");
    }

});

// IMÁGENES HÁBITOS
const imagenesHabitos = [
    "../../../shared/assets/images/Hidratacion.jfif",
    "../../../shared/assets/images/Sueno1.jpg"
];

// IMÁGENES EMOCIONES

const imagenesEmociones = [
    "../../../shared/assets/images/AnimoFeliz.jpg",
    "../../../shared/assets/images/Animotriste.jpg",
    "../../../shared/assets/images/Animoenojado.jpg"
];

// HIDRATACIÓN Y SUEÑO

let indiceHabitos = 0;

const imgHabitos = document.getElementById("img-habitos");

if (imgHabitos) {

    setInterval(() => {

        imgHabitos.classList.add("fade-out");

        setTimeout(() => {

            indiceHabitos++;

            if (indiceHabitos >= imagenesHabitos.length) {
                indiceHabitos = 0;
            }

            imgHabitos.src = imagenesHabitos[indiceHabitos];

            imgHabitos.classList.remove("fade-out");

        }, 400);

    }, 3000);

}

// ESTADO EMOCIONAL
let indiceEmociones = 0;

const imgEmociones = document.getElementById("img-emociones");

if (imgEmociones) {

    setInterval(() => {

        imgEmociones.classList.add("fade-out");

        setTimeout(() => {

            indiceEmociones++;

            if (indiceEmociones >= imagenesEmociones.length) {
                indiceEmociones = 0;
            }

            imgEmociones.src = imagenesEmociones[indiceEmociones];

            imgEmociones.classList.remove("fade-out");

        }, 400);

    }, 3500);

}




document.addEventListener("DOMContentLoaded", () => {

    const wrapper = document.querySelector(".biblioteca-wrapper");
    const prevBtn = document.querySelector(".prev");
    const nextBtn = document.querySelector(".next");

    if (!wrapper || !prevBtn || !nextBtn) return;

    const getScrollAmount = () => {
        const card = wrapper.querySelector(".biblioteca-card");
        const cardsContainer = wrapper.querySelector(".biblioteca-cards");
        const gap = cardsContainer ? parseFloat(getComputedStyle(cardsContainer).gap) || 24 : 24;
        return card ? card.offsetWidth + gap : 350;
    };

    // BOTONES
    nextBtn.addEventListener("click", () => {
        wrapper.scrollBy({
            left: getScrollAmount(),
            behavior: "smooth"
        });
    });

    prevBtn.addEventListener("click", () => {
        wrapper.scrollBy({
            left: -getScrollAmount(),
            behavior: "smooth"
        });
    });

    // DRAG SUAVE CON INERCIA (MOUSE) — en touch se usa el scroll nativo fluido del navegador
    let isDragging = false;
    let startX = 0;
    let startScrollLeft = 0;
    let velocity = 0;
    let lastX = 0;
    let lastTime = 0;
    let momentumId = null;

    const stopMomentum = () => {
        if (momentumId) {
            cancelAnimationFrame(momentumId);
            momentumId = null;
        }
    };

    const startMomentum = () => {
        stopMomentum();
        const friction = 0.93;
        const step = () => {
            if (Math.abs(velocity) < 0.4) {
                momentumId = null;
                return;
            }
            wrapper.scrollLeft -= velocity;
            velocity *= friction;
            momentumId = requestAnimationFrame(step);
        };
        momentumId = requestAnimationFrame(step);
    };

    wrapper.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        stopMomentum();
        isDragging = true;
        wrapper.classList.add("dragging");
        startX = e.pageX;
        lastX = e.pageX;
        lastTime = performance.now();
        startScrollLeft = wrapper.scrollLeft;
        velocity = 0;
    });

    const endDrag = () => {
        if (!isDragging) return;
        isDragging = false;
        wrapper.classList.remove("dragging");
        if (Math.abs(velocity) > 0.8) {
            startMomentum();
        }
    };

    wrapper.addEventListener("mouseleave", endDrag);
    window.addEventListener("mouseup", endDrag);

    wrapper.addEventListener("mousemove", (e) => {
        if (!isDragging) return;
        e.preventDefault();

        const now = performance.now();
        const dt = Math.max(now - lastTime, 1);
        const dx = e.pageX - lastX;
        velocity = (dx / dt) * 16;

        lastX = e.pageX;
        lastTime = now;

        wrapper.scrollLeft = startScrollLeft - (e.pageX - startX);
    });
});
const menuToggle = document.querySelector(".menu-toggle");
const nav = document.querySelector("nav");

if (menuToggle && nav) {
    // Asegurar botones de Iniciar sesión y Registrarse en el menú hamburguesa en todas las páginas de la landing
    const navList = nav.querySelector("ul");
    if (navList && !navList.querySelector(".nav-auth-mobile")) {
        const authLi = document.createElement("li");
        authLi.className = "nav-auth-mobile";
        authLi.innerHTML = `
            <a href="../../../auth/presentation/pages/login.html" class="nav-mobile-login">Iniciar sesión</a>
            <a href="../../../auth/presentation/pages/register.html" class="nav-mobile-register">Registrarse</a>
        `;
        navList.appendChild(authLi);
    }

    menuToggle.addEventListener("click", () => {
        const abierto = nav.classList.toggle("active");
        menuToggle.setAttribute("aria-expanded", String(abierto));
        if (abierto) {
            nav.classList.remove("nav--hidden");
        }
    });
    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && nav.classList.contains("active")) {
            nav.classList.remove("active");
            menuToggle.setAttribute("aria-expanded", "false");
            menuToggle.focus();
        }
    });
    document.addEventListener("click", (e) => {
        if (nav.classList.contains("active") && !nav.contains(e.target)) {
            nav.classList.remove("active");
            menuToggle.setAttribute("aria-expanded", "false");
        }
    });
}

// Scroll unificado (60fps con rAF): navbar hide/show + barra de progreso de lectura
document.addEventListener("DOMContentLoaded", () => {
    const progressBar = document.createElement("div");
    progressBar.className = "scroll-progress-bar";
    progressBar.setAttribute("aria-hidden", "true");
    document.body.prepend(progressBar);

    let lastScrollY = window.scrollY || 0;
    let ticking = false;

    const onScrollFrame = () => {
        const currentScrollY = Math.max(window.scrollY || 0, 0);
        const delta = currentScrollY - lastScrollY;

        if (nav) {
            nav.classList.toggle("nav--scrolled", currentScrollY > 24);
            if (nav.classList.contains("active") || currentScrollY <= 30) {
                nav.classList.remove("nav--hidden");
            } else if (delta > 6 && currentScrollY > 70) {
                nav.classList.add("nav--hidden");
            } else if (delta < -4) {
                nav.classList.remove("nav--hidden");
            }
        }

        const docHeight = document.documentElement.scrollHeight - window.innerHeight;
        const progress = docHeight > 0 ? Math.min(Math.max(currentScrollY / docHeight, 0), 1) : 0;
        progressBar.style.transform = `scaleX(${progress})`;

        lastScrollY = currentScrollY;
        ticking = false;
    };

    window.addEventListener("scroll", () => {
        if (!ticking) {
            window.requestAnimationFrame(onScrollFrame);
            ticking = true;
        }
    }, { passive: true });

    onScrollFrame();
});

// Modo oscuro / bajo estímulo y controles de accesibilidad visual
const btnModoOscuro = document.getElementById("btnModoOscuro");
if (btnModoOscuro) {
    btnModoOscuro.addEventListener("click", () => {
        const activo = document.body.classList.toggle("modo-oscuro");
        btnModoOscuro.setAttribute("aria-pressed", String(activo));
    });
}

const btnZoomTexto = document.getElementById("btnZoomTexto");
const btnTamanioTexto = document.getElementById("btnTamanioTexto");
[btnZoomTexto, btnTamanioTexto].forEach(btn => {
    if (!btn) return;
    btn.addEventListener("click", () => {
        const activo = document.body.classList.toggle("texto-grande");
        if (btnZoomTexto) btnZoomTexto.setAttribute("aria-pressed", String(activo));
        if (btnTamanioTexto) btnTamanioTexto.setAttribute("aria-pressed", String(activo));
    });
});

// Selector interactivo de estado en Funciones
document.addEventListener("DOMContentLoaded", () => {
    const moodButtons = document.querySelectorAll(".np-mood-btn");
    const moodLabel = document.getElementById("moodSelectedLabel");
    if (!moodButtons.length || !moodLabel) return;

    moodButtons.forEach(btn => {
        btn.addEventListener("click", () => {
            moodButtons.forEach(b => b.classList.remove("is-selected"));
            btn.classList.add("is-selected");
            moodLabel.textContent = btn.dataset.state || btn.textContent.trim();
        });
    });
});

// Filtro de categorías en Recursos
document.addEventListener("DOMContentLoaded", () => {
    const filterButtons = document.querySelectorAll(".np-filter-btn");
    const cards = document.querySelectorAll("#recursosGrid .np-article-card");
    if (!filterButtons.length || !cards.length) return;

    filterButtons.forEach(btn => {
        btn.addEventListener("click", () => {
            const filter = btn.dataset.filter;
            filterButtons.forEach(b => b.classList.remove("is-active"));
            btn.classList.add("is-active");

            cards.forEach(card => {
                const match = filter === "all" || card.dataset.category === filter;
                card.classList.toggle("is-hidden", !match);
            });
        });
    });
});
/*FUNCION DE ANIMAR NUMEROS EN PROPOSITO:*/ 
document.addEventListener("DOMContentLoaded", () => {

    const statsSection = document.querySelector(".estadisticas");

    if (!statsSection) return;

    let animated = false;

    function animateValue(id, start, end, duration, suffix = "") {
        const element = document.getElementById(id);
        let current = start;
        const increment = end / (duration / 16);

        const timer = setInterval(() => {
            current += increment;

            if (current >= end) {
                current = end;
                clearInterval(timer);
            }

            element.textContent = Math.floor(current) + suffix;

        }, 16);
    }

    const observer = new IntersectionObserver((entries) => {
        entries.forEach(entry => {

            if (entry.isIntersecting && !animated) {
                animated = true;
                const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
                if (reduceMotion) return; // Respeta prefers-reduced-motion manteniendo los valores finales del HTML

                animateValue("stat1", 0, 51, 1800, "%");
                animateValue("stat2", 0, 34, 1800, "+");
                animateValue("stat3", 0, 4, 1800, "–8 años");
            }

        });
    }, {
        threshold: 0.35
    });

    observer.observe(statsSection);

});
/*Login de iniciar sesion*/
const btnLogin = document.getElementById("btnLogin");

if (btnLogin) {
    btnLogin.addEventListener("click", () => {
        window.location.href = "../../../auth/presentation/pages/login.html";
    });
}
/*Boton para registrarse*/
const btnRegister = document.getElementById("btnRegister");

if (btnRegister) {
    btnRegister.addEventListener("click", () => {
        window.location.href = "../../../auth/presentation/pages/register.html";
    });
}
/*Funcionalidad agendar cita*/
const btnCita = document.getElementById("btnCita");

if(btnCita){
    btnCita.addEventListener("click", () => {
        window.location.href = "cita.html";
    });
} 
/*Funcionalidad para abrir el modal de información de Saber más*/

const modal = document.getElementById("modalInfo");
const btnSaberMas = document.querySelector(".btn-saber-mas");
const closeModal = document.querySelector(".close-modal");

if (modal && btnSaberMas && closeModal) {
    btnSaberMas.addEventListener("click", () => {
        modal.style.display = "flex";
    });

    closeModal.addEventListener("click", () => {
        modal.style.display = "none";
    });

    window.addEventListener("click", (e) => {
        if (e.target === modal) {
            modal.style.display = "none";
        }
    });
}
/*Animacion al hacer scroll la app desing*/
const animatedElements = document.querySelectorAll('.fade-up, .slide-up');

const observer = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
        if(entry.isIntersecting){
            entry.target.classList.add('show');
        }
    });
}, {
    threshold: 0.2
});

animatedElements.forEach(el => observer.observe(el));
/* ===========================================================
LÓGICA PARA EL FORMULARIO DE ONBOARDING
   =========================================================== */
const formularioOnboarding = document.getElementById("formulario-onboarding"); // Asegúrate de que tu <form> en el HTML tenga este ID

if (formularioOnboarding) {
    formularioOnboarding.addEventListener("submit", async (e) => {
        e.preventDefault(); // Evita que la página se recargue sola

        // Captura los valores de tus campos (ajusta los selectores según los IDs o clases de tus inputs en el HTML)
        const etapaSeleccionada = document.querySelector('input[name="etapa"]:checked')?.value || "Perimenopausa";
        
        // Ejemplo si tus síntomas son checkboxes seleccionados
        const sintomasSeleccionados = Array.from(document.querySelectorAll('input[name="sintomas"]:checked'))
            .map(checkbox => checkbox.value);

        const queBuscasSeleccionado = document.querySelector('input[name="queBuscas"]:checked')?.value || "Comunidad de apoyo";

        const datosOnboarding = {
            etapa: etapaSeleccionada,
            sintomas: sintomasSeleccionados.length > 0 ? sintomasSeleccionados : ["Cambios de ánimo"],
            queBuscas: queBuscasSeleccionado
        };

        try {
            const respuesta = await fetch(`${(window.NeuroPausaConfig ? window.NeuroPausaConfig.API_URL : (['127.0.0.1', 'localhost', '::1', '[::1]'].includes(window.location.hostname) ? 'http://127.0.0.1:5000' : 'https://neuropausa-backend-v2.onrender.com'))}/api/completar-onboarding`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                credentials: "include", // <--- ESTO ES LO CLAVE PARA QUE VIAJE LA SESIÓN
                body: JSON.stringify(datosOnboarding)
            });

            const resultado = await respuesta.json();

            if (respuesta.ok) {
                console.log("Onboarding guardado exitosamente:", resultado);
                // Aquí puedes redirigir al usuario a la pantalla principal de tu app
                // window.location.href = "index.html"; 
            } else {
                console.error("Error del servidor:", resultado.error);
                alert("Error: " + resultado.error);
            }
        } catch (error) {
            console.error("Error de red al conectar con el backend:", error);
            alert("No se pudo conectar con el servidor.");
        }
    });
}

/* ===========================================================
   REVEAL ESCALONADO CON INTERSECTION OBSERVER
   =========================================================== */
document.addEventListener("DOMContentLoaded", () => {
    const selectors = [
        ".tarjeta",
        ".Tarjeta",
        ".Articulos",
        ".Disenado",
        ".card-biblioteca-landing",
        ".stat-card",
        ".card-valor",
        ".mini-card",
        ".guia-detalle-card",
        ".info-legal-card",
        ".problema-item",
        ".feature-item",
        ".recurso-guia-card",
        ".faq-item",
        ".recursos-cta-banner"
    ];

    const targets = document.querySelectorAll(selectors.join(", "));
    if (!targets.length) return;

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduceMotion) return;

    targets.forEach((el, idx) => {
        el.classList.add("np-reveal");
        const stagger = (idx % 3) * 45;
        el.style.setProperty("--np-delay", `${stagger}ms`);
    });

    const revealObserver = new IntersectionObserver((entries, obs) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add("np-reveal--visible");
                obs.unobserve(entry.target);
            }
        });
    }, {
        threshold: 0.08,
        rootMargin: "0px 0px -15px 0px"
    });

    targets.forEach(el => revealObserver.observe(el));
});

/* ===========================================================
   MICRO-INTERACCIÓN 3D TILT LIGERA CON rAF (DESKTOP)
   =========================================================== */
document.addEventListener("DOMContentLoaded", () => {
    const canHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!canHover || reduceMotion) return;

    const tiltCards = document.querySelectorAll(".tarjeta, .card-biblioteca-landing, .card-valor, .mini-card, .recurso-guia-card");
    tiltCards.forEach(card => {
        card.classList.add("np-tilt-card");
        let rafId = null;
        let rect = null;

        card.addEventListener("mouseenter", () => {
            rect = card.getBoundingClientRect();
        });

        card.addEventListener("mousemove", (e) => {
            if (rafId || !rect) return;
            const clientX = e.clientX;
            const clientY = e.clientY;
            rafId = requestAnimationFrame(() => {
                const x = (clientX - rect.left) / rect.width - 0.5;
                const y = (clientY - rect.top) / rect.height - 0.5;
                const rotateX = (-y * 4).toFixed(2);
                const rotateY = (x * 4).toFixed(2);
                card.style.transform = `perspective(800px) rotateX(${rotateX}deg) rotateY(${rotateY}deg) translateY(-3px)`;
                rafId = null;
            });
        });

        card.addEventListener("mouseleave", () => {
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = null;
            }
            rect = null;
            card.style.transform = "";
        });
    });
});

/* ===========================================================
   ANIMACIÓN DE CARGA EN BARRA DE HIDRATACIÓN Y SUEÑO (INICIO)
   =========================================================== */
document.addEventListener("DOMContentLoaded", () => {
    const barraLlena = document.querySelector(".Barra-blanca-Llena");
    const textoMeta = document.querySelector(".Hidratacion .text-meta");
    const cardHidratacion = document.querySelector(".Tarjeta.Hidratacion");
    if (!barraLlena || !cardHidratacion) return;

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduceMotion) {
        barraLlena.classList.add("cargando-activa");
        return;
    }

    let animada = false;
    const animarCarga = () => {
        if (animada) return;
        animada = true;
        barraLlena.classList.add("cargando-activa");

        if (textoMeta) {
            const target = 75;
            const duration = 1400;
            const start = performance.now();
            const step = (now) => {
                const elapsed = now - start;
                const progress = Math.min(elapsed / duration, 1);
                const eased = 1 - Math.pow(1 - progress, 3);
                textoMeta.textContent = `Meta diaria: ${Math.round(eased * target)}%`;
                if (progress < 1) {
                    requestAnimationFrame(step);
                }
            };
            requestAnimationFrame(step);
        }
    };

    const obs = new IntersectionObserver((entries, observer) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                animarCarga();
                observer.unobserve(entry.target);
            }
        });
    }, { threshold: 0.35 });

    obs.observe(cardHidratacion);
});